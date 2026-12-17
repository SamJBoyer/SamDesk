"""The graph runner process (#496): ``python -m samdesk_runtime.runner``.

A fixture graph of test models (``tests/runner_nodes``, found through
``SAMDESK_NODES_ROOT``) runs with no canvas. Real Redis (the fenced test
port) throughout. Three ways in:

- in-process: a :class:`GraphRunner` serving on a thread, with a fake
  Supervisor answering ``RUNNER:BACKEND``;
- the real module as a child process (crash, restore, reload re-import);
- end to end: the real Supervisor (#497) spawns the real runner module.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import pytest
from samdesk_contracts.graph_file import read_graph_document
from samdesk_contracts.node_runtime import pid_is_alive
from samdesk_contracts.runner import protocol as rp
from samdesk_contracts.supervisor_client import SUPERVISOR_ALIVE_KEY
from samdesk_runtime.runner import GraphRunner, Liveness, ModelCatalog

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"
FIXTURE_NODES = Path(__file__).with_name("runner_nodes")


# --- helpers -----------------------------------------------------------------


def _wait(predicate, timeout: float = 15.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def ask(client, request: rp.Request, timeout: float = 20.0) -> rp.Reply:
    client.xadd(request.stream, request.fields(), maxlen=rp.STREAM_MAXLEN, approximate=True)
    key = rp.reply_key(request.id)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        got = client.xread({key: "0"}, count=1, block=500)
        for _s, entries in got or ():
            client.delete(key)
            return rp.parse_reply(entries[0][1])
    return rp.timeout_reply(request.id)


def member(client, graph: str, member_id: str) -> Optional[rp.MemberSnapshot]:
    fields = client.hgetall(rp.member_key(graph, member_id))
    return rp.parse_member_snapshot(fields) if fields else None


def state(client, graph: str) -> Optional[rp.GraphSnapshot]:
    fields = client.hgetall(rp.state_key(graph))
    return rp.parse_graph_snapshot(fields) if fields else None


def events(client, graph: str) -> list[rp.Event]:
    return [rp.parse_event(f) for _id, f in client.xrange(rp.events_stream(graph))]


def conn(src: str, src_pin: str, dst: str, dst_pin: str, kind: str) -> dict[str, Any]:
    return {
        "src": {"member_id": src, "name": src_pin, "role": "out"},
        "dst": {"member_id": dst, "name": dst_pin, "role": "in"},
        "kind": kind,
    }


def record(member_id: str, node_name: str, x: float = 0.0, **extra: Any) -> dict[str, Any]:
    return {"type": "samdesk", "member_id": member_id, "node_name": node_name, "position": [x, 0.0], **extra}


FIXTURE_GRAPH = {
    "members": {
        "c1": record("c1", "RunnerTestCounter", parameters={"step": "2"}),
        "c2": record("c2", "RunnerTestCounter", 100, parameters={"step": "10"}),
        "c3": record("c3", "RunnerTestCounter", 200),
        "w1": record("w1", "RunnerTestWorker", 300, parameters={"MODEL": "gpt-x", "NOTE": "kept"}),
        "n1": record("n1", "RunnerTestNoModel", 400, parameters={"FOO": "bar"}),
    },
    "connections": [
        conn("c1", "when", "c2", "when", "when"),
        conn("c1", "count", "c2", "level", "signal"),
        # A file saved before the WHEN rename: legacy pin names and kind.
        conn("c2", "wildcard", "c3", "poll", "poll"),
        # A no-model member still holds an addressing cable to the back-end
        # node; the saved end name "where" seats on the task pin.
        conn("n1", "task", "w1", "where", "where"),
        # A saved "why" end seats on the work_order pin and takes its kind.
        conn("c1", "why", "n1", "why", "why"),
    ],
}


def write_graph(graphs: Path, name: str, document: dict = FIXTURE_GRAPH) -> Path:
    path = graphs / f"{name}.json"
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    return path


class FakeSupervisor:
    """Answers ``RUNNER:BACKEND`` as group ``supervisor`` and records what it was asked."""

    def __init__(self, client) -> None:
        self.client = client
        self.requests: list[rp.Request] = []
        self.refuse: dict[str, str] = {}  # member_id -> error code
        self._stop = threading.Event()
        try:
            client.xgroup_create(rp.BACKEND_STREAM, rp.SUPERVISOR_GROUP, id="0", mkstream=True)
        except Exception:  # noqa: BLE001 - BUSYGROUP
            pass
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                got = self.client.xreadgroup(
                    rp.SUPERVISOR_GROUP, "fake", {rp.BACKEND_STREAM: ">"}, count=10, block=200
                )
            except Exception:  # noqa: BLE001
                return
            for _s, entries in got or ():
                for entry_id, fields in entries:
                    request = rp.parse_request(fields, rp.BACKEND)
                    self.requests.append(request)
                    mid = request.body["member_id"]
                    if mid in self.refuse:
                        reply = rp.reply_error(request.id, self.refuse[mid], f"refused {mid}")
                    elif request.op == "ensure":
                        reply = rp.reply_ok(request.id, {"unique_id": f"u-{mid}", "launched": True})
                    else:
                        reply = rp.reply_ok(request.id, {"stopped": 1})
                    self.client.xadd(request.reply_key, reply.fields())
                    self.client.expire(request.reply_key, rp.REPLY_TTL_SEC)
                    self.client.xack(rp.BACKEND_STREAM, rp.SUPERVISOR_GROUP, entry_id)

    def ops(self) -> list[tuple[str, str]]:
        return [(r.op, r.body["member_id"]) for r in self.requests]

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)


# --- fixtures ----------------------------------------------------------------


@pytest.fixture
def runner_nodes(monkeypatch) -> Path:
    """Discovery sees only the fixture nodes. ``PYTHONPATH`` is restored afterwards
    (``apply_import_path`` rewrites it)."""
    monkeypatch.setenv("SAMDESK_NODES_ROOT", str(FIXTURE_NODES))
    monkeypatch.setenv("PYTHONPATH", os.environ.get("PYTHONPATH", ""))
    return FIXTURE_NODES


@pytest.fixture
def graphs(tmp_path) -> Path:
    path = tmp_path / "graphs"
    path.mkdir()
    return path


@pytest.fixture
def fake_supervisor(redis_client):
    supervisor = FakeSupervisor(redis_client)
    yield supervisor
    supervisor.close()


@pytest.fixture
def start_runner(redis_client, graphs, runner_nodes):
    made: list[tuple[GraphRunner, threading.Thread]] = []
    url = os.environ["REDIS_URL"]

    def start(graph: str, **options: Any) -> tuple[GraphRunner, threading.Thread]:
        settings = dict(
            runner_id=uuid.uuid4().hex,
            redis_url=url,
            graphs_root=graphs,
            supervisor_grace=None,
            hard_exit=False,
            heartbeat_interval=0.5,
            reload_backend_wait=3.0,
        )
        settings.update(options)
        runner = GraphRunner(graph, **settings)
        runner.open()
        thread = threading.Thread(target=runner.serve, daemon=True, name=f"test-runner-{graph}")
        thread.start()
        made.append((runner, thread))
        return runner, thread

    yield start
    for runner, thread in made:
        if thread.is_alive():
            runner.scheduler.stop()
            thread.join(timeout=5)
        runner.close()


def _ready(client, graph: str, *members: str) -> bool:
    snap = state(client, graph)
    return snap is not None and snap.status == rp.GRAPH_RUNNING and all(
        member(client, graph, m) is not None for m in members
    )


# --- shared graph loading ---------------------------------------------------------


def test_canvas_and_runner_share_graph_validation() -> None:
    from samdesk_canvas.board import graph_model
    from samdesk_contracts import graph_file

    assert graph_model.read_graph_document is graph_file.read_graph_document
    assert graph_model.GraphError is graph_file.GraphError
    assert graph_model.GraphDocument is graph_file.GraphDocument
    assert graph_file.seat_pin_name("wildcard", ["when"]) == "when"
    assert graph_file.seat_pin_name("wildcard", ["wildcard", "when"]) == "wildcard"
    assert graph_file.seat_pin_name("git", None) == "git"
    assert graph_file.seat_pin_name("gh", ["task"]) == "gh"


def test_catalog_finds_models_and_reports_the_rest(runner_nodes) -> None:
    catalog = ModelCatalog()
    counter = catalog.lookup("RunnerTestCounter")
    assert counter.model is not None and counter.model.__name__ == "CounterModel"
    assert not counter.failed and counter.problem == ""
    no_model = catalog.lookup("RunnerTestNoModel")
    assert no_model.model is None and not no_model.failed and no_model.problem == ""
    missing = catalog.lookup("NoSuchNode")
    assert missing.model is None and not missing.failed and "not installed" in missing.problem
    from samdesk_contracts import discover_models, load_model_spec

    assert load_model_spec("RunnerTestWorker").model.backends == ("RunnerTestWorker",)
    assert load_model_spec("RunnerTestNoModel") is None
    assert set(discover_models()) == {"RunnerTestCounter", "RunnerTestWorker"}


# --- in-process runner -------------------------------------------------------------


def test_fixture_graph_runs_headless(redis_client, graphs, start_runner, fake_supervisor) -> None:
    write_graph(graphs, "alpha")
    runner, _thread = start_runner("alpha")
    assert _wait(lambda: _ready(redis_client, "alpha", "c1", "c2", "c3", "w1", "n1"))

    beat = redis_client.hgetall(rp.heartbeat_key("alpha"))
    assert beat["runner_id"] == runner.runner_id and beat["status"] == rp.GRAPH_RUNNING
    assert 0 < redis_client.ttl(rp.heartbeat_key("alpha")) <= rp.RUNNER_HEARTBEAT_TTL_SEC

    snap = state(redis_client, "alpha")
    assert snap.runner_id == runner.runner_id and snap.rev == 0
    assert list(snap.document["members"]) == ["c1", "c2", "c3", "w1", "n1"]
    cables = snap.document["connections"]
    # The legacy cable is seated on the live pins and kind; the where cable is a task cable.
    assert conn("c2", "when", "c3", "when", "when") in cables
    assert conn("n1", "task", "w1", "task", "task") in cables
    assert conn("c1", "work_order", "n1", "why", "work_order") in cables
    assert len(cables) == 5

    assert member(redis_client, "alpha", "c1").status == rp.MEMBER_OK
    no_model = member(redis_client, "alpha", "n1")
    assert no_model.status == rp.MEMBER_NO_MODEL and no_model.parameters == {"FOO": "bar"}

    # The back-end-only node asked the Supervisor for its back-end with its
    # back-end parameters from the graph file, and nothing else did.
    assert _wait(lambda: member(redis_client, "alpha", "w1").backends == {"RunnerTestWorker": "u-w1"})
    (ensure,) = fake_supervisor.requests
    assert ensure.op == "ensure" and ensure.body["endpoint"] == "RunnerTestWorker"
    assert ensure.body["parameters"] == {"MODEL": "gpt-x", "MEMBER_ID": "w1"}

    # A WHEN cascade through two cables, values before WHEN.
    fired = ask(redis_client, rp.action_call("alpha", "c1", "FIRE"))
    assert fired.ok, fired
    # c2 adds its step (10) and fires on; c3 has no step, so adds 1.
    assert _wait(lambda: member(redis_client, "alpha", "c3").state.get("count") == 1)
    assert member(redis_client, "alpha", "c2").state["count"] == 10
    whens = [(e.body["member_id"], e.body["pin"]) for e in events(redis_client, "alpha") if e.type == rp.EV_WHEN]
    assert whens[:2] == [("c1", "when"), ("c2", "when")]
    # The logic tick runs with no frame tick.
    assert _wait(lambda: member(redis_client, "alpha", "c1").state.get("ticks", 0) >= 5, 5)


def test_actions_round_trip(redis_client, graphs, start_runner, fake_supervisor) -> None:
    write_graph(graphs, "alpha")
    runner, _thread = start_runner("alpha")
    assert _wait(lambda: _ready(redis_client, "alpha", "c1"))

    bumped = ask(redis_client, rp.action_call("alpha", "c1", "bump", {"by": 3}))
    assert bumped.ok and bumped.result == 3
    # The output travels to c2's level input, and both snapshots are published.
    assert _wait(lambda: member(redis_client, "alpha", "c2").state.get("level") == 3)
    c1 = member(redis_client, "alpha", "c1")
    assert c1.state["count"] == 3 and c1.outputs == {"count": 3}

    label = ask(redis_client, rp.action_call("alpha", "c1", "SET_LABEL", {"text": "hi"}))
    assert label.ok and label.result is None
    assert _wait(lambda: member(redis_client, "alpha", "c1").state.get("label") == "hi")

    for request, code in (
        (rp.action_call("alpha", "zz", "BUMP", {"by": 1}), rp.E_UNKNOWN_MEMBER),
        (rp.action_call("alpha", "c1", "NOPE"), rp.E_UNKNOWN_ACTION),
        (rp.action_call("alpha", "c1", "BUMP", {"by": "x"}), rp.E_BAD_REQUEST),
        (rp.action_call("alpha", "n1", "ANY"), rp.E_NOT_RUNNING),
    ):
        reply = ask(redis_client, request)
        assert not reply.ok and reply.error == code, (request.body, reply)

    # A wrong version gets an error reply, not silence.
    bad = rp.action_call("alpha", "c1", "BUMP", {"by": 1})
    redis_client.xadd(bad.stream, dict(bad.fields(), v="2"))
    key = rp.reply_key(bad.id)
    assert _wait(lambda: redis_client.exists(key))
    refused = rp.parse_reply(redis_client.xrange(key)[0][1])
    assert not refused.ok and refused.error == rp.E_BAD_VERSION
    # A request read after its deadline is not run (an entry id from 1970 is
    # long past any timeout; it is handed to the reader as it would read it).
    late = rp.action_call("alpha", "c1", "BUMP", {"by": 100})
    runner._receive(redis_client, late.stream, "1000-0", late.fields())
    expired = rp.parse_reply(redis_client.xrange(rp.reply_key(late.id))[0][1])
    assert not expired.ok and expired.error == rp.E_EXPIRED
    reply = ask(redis_client, rp.action_call("alpha", "c1", "BUMP", {"by": 1}))
    assert reply.ok and reply.result == 4


def test_design_commands_apply_live_and_persist(redis_client, graphs, start_runner, fake_supervisor) -> None:
    path = write_graph(graphs, "alpha")
    start_runner("alpha")
    assert _wait(lambda: _ready(redis_client, "alpha", "c1"))
    cursor = redis_client.xrevrange(rp.events_stream("alpha"), count=1)[0][0]

    added = ask(
        redis_client,
        rp.design_add_member("alpha", record("c9", "RunnerTestCounter", 500, parameters={"step": "3"})),
    )
    assert added.ok and added.result == {"rev": 1, "changed": True}, added
    on_disk = read_graph_document(path)
    assert on_disk.members["c9"]["node_name"] == "RunnerTestCounter"
    assert on_disk.members["c9"]["parameters"] == {"step": "3"}
    assert state(redis_client, "alpha").rev == 1
    assert "c9" in state(redis_client, "alpha").document["members"]
    assert _wait(lambda: member(redis_client, "alpha", "c9") is not None)
    later = [rp.parse_event(f) for _i, f in redis_client.xrange(rp.events_stream("alpha"), min=f"({cursor}")]
    assert any(e.type == rp.EV_DESIGN and e.body["rev"] == 1 for e in later)
    # The same member id again: the requester can tell its first request landed.
    again = ask(redis_client, rp.design_add_member("alpha", record("c9", "RunnerTestCounter")))
    assert not again.ok and again.error == rp.E_CONFLICT

    cable = conn("c1", "when", "c9", "when", "when")
    connected = ask(redis_client, rp.design_connect("alpha", cable))
    assert connected.ok and connected.result == {"rev": 2, "changed": True}
    assert cable in read_graph_document(path).connections
    assert ask(redis_client, rp.design_connect("alpha", cable)).result == {"rev": 2, "changed": False}
    wrong = ask(redis_client, rp.design_connect("alpha", conn("c1", "count", "c9", "when", "signal")))
    assert not wrong.ok and wrong.error == rp.E_CONFLICT

    # The new member is live: a FIRE on c1 reaches it.
    assert ask(redis_client, rp.action_call("alpha", "c1", "FIRE")).ok
    assert _wait(lambda: member(redis_client, "alpha", "c9").state.get("count") == 3)

    params = ask(redis_client, rp.design_set_parameters("alpha", "c9", {"step": "5"}))
    assert params.ok and params.result["changed"] is True
    assert read_graph_document(path).members["c9"]["parameters"] == {"step": "5"}
    unknown = ask(redis_client, rp.design_set_parameters("alpha", "c9", {"nope": "1"}))
    assert not unknown.ok and unknown.error == rp.E_BAD_REQUEST
    # A no-model member keeps raw graph strings.
    raw = ask(redis_client, rp.design_set_parameters("alpha", "n1", {"FOO": "baz", "NEW": "1"}))
    assert raw.ok and raw.result["changed"] is True
    assert read_graph_document(path).members["n1"]["parameters"] == {"FOO": "baz", "NEW": "1"}

    placed = ask(redis_client, rp.design_place("alpha", "c9", [10, 20], size=[300, 200]))
    assert placed.ok
    rec = read_graph_document(path).members["c9"]
    assert rec["position"] == [10.0, 20.0] and rec["data"] == {"width": 300.0, "height": 200.0}

    renamed = ask(redis_client, rp.design_rename("alpha", "c9", "  Tick   counter "))
    assert renamed.ok and renamed.result["changed"] is True
    assert read_graph_document(path).members["c9"]["nickname"] == "Tick counter"
    same = ask(redis_client, rp.design_rename("alpha", "c9", "Tick counter"))
    assert same.ok and same.result == {"rev": renamed.result["rev"], "changed": False}
    assert ask(redis_client, rp.design_rename("alpha", "nope", "x")).error == rp.E_UNKNOWN_MEMBER
    with pytest.raises(rp.ProtocolError):  # a blank label is refused by the writer
        rp.design_rename("alpha", "c9", "   ")

    disconnected = ask(redis_client, rp.design_disconnect("alpha", cable))
    assert disconnected.ok and disconnected.result["changed"] is True
    assert cable not in read_graph_document(path).connections

    removed = ask(redis_client, rp.design_remove_member("alpha", "c1"))
    assert removed.ok, removed
    doc = read_graph_document(path)
    assert "c1" not in doc.members
    assert not any("c1" in (c["src"]["member_id"], c["dst"]["member_id"]) for c in doc.connections)
    assert not redis_client.exists(rp.member_key("alpha", "c1"))
    gone = ask(redis_client, rp.design_remove_member("alpha", "c1"))
    assert not gone.ok and gone.error == rp.E_UNKNOWN_MEMBER

    # Save captures every model's parameters (c3 had none in the file; its
    # model declares step). A second save changes nothing but still writes.
    saved = ask(redis_client, rp.design_save("alpha"))
    assert saved.ok and saved.result["changed"] is True
    assert read_graph_document(path).members["c3"]["parameters"] == {"step": ""}
    path.unlink()
    again = ask(redis_client, rp.design_save("alpha"))
    assert again.ok and again.result == {"rev": saved.result["rev"], "changed": False}
    assert path.is_file()
    assert state(redis_client, "alpha").rev == saved.result["rev"]


def test_backend_members_ensure_release_and_refusals(redis_client, graphs, start_runner, fake_supervisor) -> None:
    path = write_graph(graphs, "alpha")
    fake_supervisor.refuse["w2"] = rp.E_CONFLICT
    start_runner("alpha")
    assert _wait(lambda: len(fake_supervisor.requests) == 1)

    # A back-end parameter change: release, then ensure with the new value.
    changed = ask(redis_client, rp.design_set_parameters("alpha", "w1", {"MODEL": "gpt-y"}))
    assert changed.ok
    assert _wait(lambda: len(fake_supervisor.requests) == 3)
    assert fake_supervisor.ops()[1:] == [("release", "w1"), ("ensure", "w1")]
    assert fake_supervisor.requests[2].body["parameters"]["MODEL"] == "gpt-y"
    # Other parameters do not touch the back-end.
    assert ask(redis_client, rp.design_set_parameters("alpha", "w1", {"NOTE": "n"})).ok
    time.sleep(0.3)
    assert len(fake_supervisor.requests) == 3

    # A refused ensure is an error event and member error text, not an exit.
    added = ask(redis_client, rp.design_add_member("alpha", record("w2", "RunnerTestWorker")))
    assert added.ok
    assert _wait(lambda: "refused" in (member(redis_client, "alpha", "w2") or rp.MemberSnapshot("alpha", "w2", "", "ok")).error)
    errors = [e for e in events(redis_client, "alpha") if e.type == rp.EV_ERROR]
    assert any(e.body["member_id"] == "w2" and e.body["code"] == rp.E_CONFLICT for e in errors)
    assert redis_client.hget(rp.heartbeat_key("alpha"), "status") == rp.GRAPH_RUNNING

    assert ask(redis_client, rp.design_remove_member("alpha", "w1")).ok
    assert _wait(lambda: fake_supervisor.ops()[-1] == ("release", "w1"))
    assert "w1" not in read_graph_document(path).members


def test_control_stop_cleans_up_and_exits(redis_client, graphs, start_runner, fake_supervisor) -> None:
    write_graph(graphs, "alpha")
    runner, thread = start_runner("alpha")
    assert _wait(lambda: _ready(redis_client, "alpha", "c1"))
    stopped = ask(redis_client, rp.control_stop("alpha", sender="supervisor"))
    assert stopped.ok and stopped.result == {}
    thread.join(timeout=5)
    assert not thread.is_alive() and runner.exit_code == 0
    assert not redis_client.exists(rp.state_key("alpha"))
    assert not redis_client.exists(rp.heartbeat_key("alpha"))
    assert not list(redis_client.scan_iter(match="RUNNER:MEMBER:alpha:*"))
    time.sleep(0.7)  # no late heartbeat or member write brings a key back
    assert not redis_client.exists(rp.heartbeat_key("alpha"), rp.state_key("alpha"))
    assert not list(redis_client.scan_iter(match="RUNNER:MEMBER:alpha:*"))
    statuses = [e.body["status"] for e in events(redis_client, "alpha") if e.type == rp.EV_STATUS]
    assert statuses[-2:] == [rp.GRAPH_RUNNING, rp.GRAPH_STOPPING]


def test_reload_keeps_state_and_reensures(redis_client, graphs, start_runner, fake_supervisor) -> None:
    write_graph(graphs, "alpha")
    start_runner("alpha")
    assert _wait(lambda: _ready(redis_client, "alpha", "c1"))
    assert ask(redis_client, rp.action_call("alpha", "c1", "BUMP", {"by": 7})).ok
    reloaded = ask(redis_client, rp.control_reload("alpha", sender="supervisor"))
    assert reloaded.ok and reloaded.result == {"members": 5, "errors": 0}, reloaded
    assert fake_supervisor.ops() == [("ensure", "w1"), ("ensure", "w1")]
    assert _wait(lambda: member(redis_client, "alpha", "c1").state.get("count") == 7)
    # Cables survived: c2's level still follows c1's count.
    assert ask(redis_client, rp.action_call("alpha", "c1", "BUMP", {"by": 1})).ok
    assert _wait(lambda: member(redis_client, "alpha", "c2").state.get("level") == 8)
    statuses = [e.body["status"] for e in events(redis_client, "alpha") if e.type == rp.EV_STATUS]
    assert statuses[-2:] == [rp.GRAPH_RELOADING, rp.GRAPH_RUNNING]


def test_restart_restores_member_state_whose_node_matches(
    redis_client, graphs, start_runner, fake_supervisor
) -> None:
    write_graph(graphs, "alpha")
    first, thread = start_runner("alpha")
    assert _wait(lambda: _ready(redis_client, "alpha", "c1"))
    assert ask(redis_client, rp.action_call("alpha", "c1", "BUMP", {"by": 7})).ok
    assert ask(redis_client, rp.action_call("alpha", "c2", "BUMP", {"by": 9})).ok
    assert _wait(lambda: member(redis_client, "alpha", "c2").state.get("count") == 9)
    # The first runner dies without cleaning up (a crash).
    first.scheduler.stop()
    thread.join(timeout=5)
    first.close()
    redis_client.delete(rp.heartbeat_key("alpha"))
    # A member hash naming another node is not restored into c2.
    redis_client.hset(rp.member_key("alpha", "c2"), "node_name", "SomethingElse")
    # A stale hash for a member no longer in the graph is dropped.
    redis_client.hset(
        rp.member_key("alpha", "ghost"),
        mapping=rp.MemberSnapshot("alpha", "ghost", "RunnerTestCounter", rp.MEMBER_OK).fields(),
    )

    second, _ = start_runner("alpha")
    assert _wait(lambda: redis_client.hget(rp.state_key("alpha"), "runner_id") == second.runner_id)
    assert _wait(lambda: member(redis_client, "alpha", "c1").state.get("count") == 7)
    assert member(redis_client, "alpha", "c2").state["count"] == 0
    assert member(redis_client, "alpha", "c2").node_name == "RunnerTestCounter"
    assert not redis_client.exists(rp.member_key("alpha", "ghost"))


def _stop_cleanly(redis_client, runner, thread) -> None:
    assert ask(redis_client, rp.control_stop("alpha", sender="supervisor")).ok
    thread.join(timeout=5)
    assert not thread.is_alive() and runner.exit_code == 0
    runner.close()


def test_a_clean_stop_keeps_member_state_for_the_next_start(
    redis_client, graphs, start_runner, fake_supervisor
) -> None:
    write_graph(graphs, "alpha")
    first, thread = start_runner("alpha")
    assert _wait(lambda: _ready(redis_client, "alpha", "c1"))
    assert ask(redis_client, rp.action_call("alpha", "c1", "BUMP", {"by": 7})).ok
    assert _wait(lambda: member(redis_client, "alpha", "c1").state.get("count") == 7)
    _stop_cleanly(redis_client, first, thread)
    # The live keys are gone; the kept copy is not, and only members with state have one.
    assert not list(redis_client.scan_iter(match="RUNNER:MEMBER:alpha:*"))
    assert redis_client.exists(rp.kept_key("alpha", "c1"))
    assert 0 < redis_client.ttl(rp.kept_key("alpha", "c1")) <= rp.KEPT_TTL_SEC

    second, _ = start_runner("alpha")
    assert _wait(lambda: redis_client.hget(rp.state_key("alpha"), "runner_id") == second.runner_id)
    assert _wait(lambda: member(redis_client, "alpha", "c1").state.get("count") == 7)
    # Single use: the member hash is the live copy now.
    assert not list(redis_client.scan_iter(match="RUNNER:KEPT:alpha:*"))


def test_kept_state_never_lands_on_another_node_or_member(
    redis_client, graphs, start_runner, fake_supervisor
) -> None:
    write_graph(graphs, "alpha")
    first, thread = start_runner("alpha")
    assert _wait(lambda: _ready(redis_client, "alpha", "c1"))
    assert ask(redis_client, rp.action_call("alpha", "c1", "BUMP", {"by": 7})).ok
    assert ask(redis_client, rp.action_call("alpha", "c2", "BUMP", {"by": 9})).ok
    assert _wait(lambda: member(redis_client, "alpha", "c2").state.get("count") == 9)
    _stop_cleanly(redis_client, first, thread)
    # c2 changed node type while the graph was closed; c3 was deleted from the file.
    document = json.loads(json.dumps(FIXTURE_GRAPH))
    document["members"]["c2"]["node_name"] = "RunnerTestWorker"
    del document["members"]["c3"]
    document["connections"] = [c for c in document["connections"] if "c3" not in (c["src"]["member_id"], c["dst"]["member_id"])]
    write_graph(graphs, "alpha", document)

    second, _ = start_runner("alpha")
    assert _wait(lambda: redis_client.hget(rp.state_key("alpha"), "runner_id") == second.runner_id)
    assert _wait(lambda: member(redis_client, "alpha", "c1").state.get("count") == 7)
    assert member(redis_client, "alpha", "c2").node_name == "RunnerTestWorker"
    assert "count" not in member(redis_client, "alpha", "c2").state
    assert not list(redis_client.scan_iter(match="RUNNER:KEPT:alpha:*"))
    assert not redis_client.exists(rp.member_key("alpha", "c3"))


def test_a_crash_while_loading_leaves_the_kept_state_for_the_next_start(
    redis_client, graphs, start_runner, fake_supervisor, monkeypatch
) -> None:
    write_graph(graphs, "alpha")
    first, thread = start_runner("alpha")
    assert _wait(lambda: _ready(redis_client, "alpha", "c1"))
    assert ask(redis_client, rp.action_call("alpha", "c1", "BUMP", {"by": 7})).ok
    assert _wait(lambda: member(redis_client, "alpha", "c1").state.get("count") == 7)
    _stop_cleanly(redis_client, first, thread)
    assert redis_client.exists(rp.kept_key("alpha", "c1"))

    def boom(self, *_a, **_kw):
        raise RuntimeError("redis write failed")

    with monkeypatch.context() as patched:
        patched.setattr(GraphRunner, "_flush", boom)
        broken = GraphRunner(
            "alpha",
            runner_id=uuid.uuid4().hex,
            redis_url=os.environ["REDIS_URL"],
            graphs_root=graphs,
            supervisor_grace=None,
            hard_exit=False,
        )
        with pytest.raises(RuntimeError):
            broken.open()
        broken.close()
    # No member hash was written, so the keep must still be there ...
    assert redis_client.exists(rp.kept_key("alpha", "c1"))
    # ... and the next start restores from it.
    redis_client.delete(rp.heartbeat_key("alpha"), rp.state_key("alpha"))
    second, _ = start_runner("alpha")
    assert _wait(lambda: redis_client.hget(rp.state_key("alpha"), "runner_id") == second.runner_id)
    assert _wait(lambda: member(redis_client, "alpha", "c1").state.get("count") == 7)


def test_removing_a_member_drops_its_kept_state(redis_client, graphs, start_runner, fake_supervisor) -> None:
    write_graph(graphs, "alpha")
    start_runner("alpha")
    assert _wait(lambda: _ready(redis_client, "alpha", "c1"))
    redis_client.hset(rp.kept_key("alpha", "c1"), mapping={"stale": "1"})
    assert ask(redis_client, rp.design_remove_member("alpha", "c1")).ok
    assert not redis_client.exists(rp.kept_key("alpha", "c1"))


def test_a_graph_that_cannot_load_exits_non_zero(redis_client, graphs, runner_nodes) -> None:
    (graphs / "broken.json").write_text("{not json", encoding="utf-8")
    runner = GraphRunner(
        "broken",
        runner_id=uuid.uuid4().hex,
        redis_url=os.environ["REDIS_URL"],
        graphs_root=graphs,
        supervisor_grace=None,
        hard_exit=False,
    )
    assert runner.main() == 2
    (error,) = [e for e in events(redis_client, "broken") if e.type == rp.EV_ERROR]
    assert "not valid JSON" in error.body["detail"]


def test_no_supervisor_means_exit(redis_client, graphs, runner_nodes) -> None:
    write_graph(graphs, "alpha", {"members": {}, "connections": []})
    runner = GraphRunner(
        "alpha",
        runner_id=uuid.uuid4().hex,
        redis_url=os.environ["REDIS_URL"],
        graphs_root=graphs,
        supervisor_grace=0.5,
        hard_exit=False,
    )
    started = time.monotonic()
    assert runner.main() == 4
    assert time.monotonic() - started < 10


def test_redis_down_means_exit() -> None:
    import redis

    client = redis.Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)
    exits: list[tuple[int, str]] = []
    done = threading.Event()

    def on_exit(code: int, reason: str) -> None:
        exits.append((code, reason))
        done.set()

    liveness = Liveness(
        "alpha", "r" * 32, client, lambda: rp.GRAPH_RUNNING, on_exit, redis_down_exit=0.5, check=0.1
    )
    liveness.start()
    assert done.wait(10)
    assert exits[0][0] == 3 and "Redis down" in exits[0][1]


# --- the real module as a child process ----------------------------------------------


def _runner_env(graphs: Path, nodes: Path, runner_id: str) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            rp.ENV_RUNNER_ID: runner_id,
            rp.ENV_GRAPH: "beta",
            "SAMDESK_GRAPHS_ROOT": str(graphs),
            "SAMDESK_NODES_ROOT": str(nodes),
            "PYTHONPATH": os.pathsep.join(str(SOURCE / p) for p in ("contracts", "runtime")),
        }
    )
    return env


def _spawn(graphs: Path, nodes: Path, log: Path) -> tuple[subprocess.Popen, str]:
    runner_id = uuid.uuid4().hex
    handle = log.open("ab")
    proc = subprocess.Popen(
        [sys.executable, "-m", "samdesk_runtime.runner", "--graph", "beta"],
        cwd=str(SOURCE),
        env=_runner_env(graphs, nodes, runner_id),
        stdout=handle,
        stderr=subprocess.STDOUT,
    )
    handle.close()
    return proc, runner_id


@pytest.fixture
def child_runners():
    procs: list[subprocess.Popen] = []
    yield procs
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)


def test_runner_module_crash_restore_reload_and_stop(
    redis_client, graphs, tmp_path, child_runners, fake_supervisor
) -> None:
    """The real ``python -m samdesk_runtime.runner``: a crash keeps member
    hashes and the next process restores them; reload re-imports an edited
    model module; stop exits 0 and removes the runner's keys."""
    nodes = tmp_path / "nodes"
    shutil.copytree(FIXTURE_NODES, nodes)
    write_graph(graphs, "beta")
    redis_client.set(SUPERVISOR_ALIVE_KEY, "test", ex=600)
    log = tmp_path / "runner-beta.md"

    proc, runner_id = _spawn(graphs, nodes, log)
    child_runners.append(proc)
    assert _wait(lambda: redis_client.hget(rp.heartbeat_key("beta"), "status") == rp.GRAPH_RUNNING, 30), log.read_text(errors="replace")
    assert redis_client.hget(rp.heartbeat_key("beta"), "runner_id") == runner_id
    assert ask(redis_client, rp.action_call("beta", "c1", "BUMP", {"by": 5})).ok
    assert _wait(lambda: member(redis_client, "beta", "c1").state.get("count") == 5)

    proc.kill()  # a crash
    proc.wait(timeout=10)
    assert member(redis_client, "beta", "c1").state["count"] == 5
    redis_client.delete(rp.heartbeat_key("beta"))

    proc, runner_id = _spawn(graphs, nodes, log)
    child_runners.append(proc)
    assert _wait(lambda: redis_client.hget(rp.heartbeat_key("beta"), "runner_id") == runner_id, 30), log.read_text(errors="replace")
    assert _wait(lambda: redis_client.hget(rp.state_key("beta"), "runner_id") == runner_id)
    assert member(redis_client, "beta", "c1").state["count"] == 5
    assert member(redis_client, "beta", "c1").state["version"] == 1

    model = nodes / "RunnerTestCounter" / "runner_test_counter_model.py"
    model.write_text(model.read_text(encoding="utf-8").replace("VERSION = 1", "VERSION = 2"), encoding="utf-8")
    reloaded = ask(redis_client, rp.control_reload("beta"))
    assert reloaded.ok and reloaded.result == {"members": 5, "errors": 0}, reloaded
    assert _wait(lambda: member(redis_client, "beta", "c1").state.get("version") == 2)
    assert member(redis_client, "beta", "c1").state["count"] == 5
    assert proc.poll() is None

    started = time.monotonic()
    stopped = ask(redis_client, rp.control_stop("beta"))
    assert stopped.ok
    assert proc.wait(timeout=5) == 0
    assert time.monotonic() - started < 5
    assert not list(redis_client.scan_iter(match="RUNNER:MEMBER:beta:*"))
    assert not redis_client.exists(rp.state_key("beta")) and not redis_client.exists(rp.heartbeat_key("beta"))
    text = log.read_text(errors="replace")
    assert "exits with code 0" in text


# --- end to end: the real Supervisor spawns the real runner ------------------------------


def test_supervisor_spawns_the_real_runner(redis_client, graphs, runner_nodes, monkeypatch) -> None:
    from samdesk_engine.supervisor import Supervisor
    from samdesk_engine.supervisor.runners import RestartPolicy

    write_graph(graphs, "gamma")
    supervisor = Supervisor(
        graphs_dir=graphs,
        running_file=graphs / "RUNNING",
        runner_monitor_interval=0.1,
        restart_policy=RestartPolicy(backoff_base=0.2, backoff_max=0.5, max_restarts=3),
    )
    assert supervisor.start()
    try:
        assert supervisor.wait_ready(20)
        started = ask(redis_client, rp.lifecycle_start("gamma", sender="canvas"), timeout=40)
        assert started.ok, started
        runner_id = started.result["runner_id"]
        assert _wait(lambda: redis_client.hget(rp.heartbeat_key("gamma"), "status") == rp.GRAPH_RUNNING, 40)
        assert redis_client.hget(rp.heartbeat_key("gamma"), "runner_id") == runner_id

        # The runner asked for the back-end-only member's back-end; the
        # Supervisor launched it with the graph file's back-end parameters.
        assert _wait(lambda: redis_client.llen("RUNNERTEST:BACKEND:w1") == 1, 30)
        launched = json.loads(redis_client.lindex("RUNNERTEST:BACKEND:w1", 0))
        assert launched["parameters"]["MODEL"] == "gpt-x"
        assert launched["parameters"]["MEMBER_ID"] == "w1"
        assert "NOTE" not in launched["parameters"]
        backend_pid = launched["pid"]
        assert _wait(lambda: member(redis_client, "gamma", "w1").backends.get("RunnerTestWorker"))
        assert member(redis_client, "gamma", "n1").status == rp.MEMBER_NO_MODEL

        bumped = ask(redis_client, rp.action_call("gamma", "c1", "BUMP", {"by": 4}))
        assert bumped.ok and bumped.result == 4

        reloaded = ask(redis_client, rp.lifecycle_reload("gamma"))
        assert reloaded.ok and reloaded.result == {"members": 5, "errors": 0}, reloaded
        assert pid_is_alive(backend_pid)
        assert redis_client.llen("RUNNERTEST:BACKEND:w1") == 1  # kept, not relaunched

        added = ask(redis_client, rp.design_add_member("gamma", record("c9", "RunnerTestCounter")))
        assert added.ok and "c9" in read_graph_document(graphs / "gamma.json").members

        # A crash: the Supervisor restarts the runner, which restores member
        # state and finds its back-end still running.
        assert _wait(lambda: member(redis_client, "gamma", "c1").state.get("count") == 4)
        os.kill(started.result["pid"], signal.SIGTERM)
        assert _wait(
            lambda: redis_client.hget(rp.heartbeat_key("gamma"), "runner_id") not in (None, runner_id), 40
        )
        assert _wait(lambda: redis_client.hget(rp.heartbeat_key("gamma"), "status") == rp.GRAPH_RUNNING, 30)
        assert _wait(lambda: member(redis_client, "gamma", "c1").state.get("count") == 4)
        assert member(redis_client, "gamma", "c9") is not None
        assert pid_is_alive(backend_pid)
        assert redis_client.llen("RUNNERTEST:BACKEND:w1") == 1

        stopped = ask(redis_client, rp.lifecycle_stop("gamma"), timeout=30)
        assert stopped.ok and stopped.result == {"stopped": True}
        assert _wait(lambda: not pid_is_alive(backend_pid), 15)
        assert not redis_client.exists(rp.heartbeat_key("gamma"))
        assert not list(redis_client.scan_iter(match="RUNNER:MEMBER:gamma:*"))
    finally:
        supervisor.stop()
