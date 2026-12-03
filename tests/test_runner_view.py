"""The viewer binding (#504): ``samdesk_ui.runner_view``, headless.

A real graph runner (``samdesk_runtime.runner.GraphRunner``, in-process on a
thread, real node models) on the fenced test Redis; the link attaches to it
exactly as the canvas does (runner.md, "Attaching a viewer"). No Dear PyGui.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from samdesk_contracts.actions import ActionError
from samdesk_contracts.runner import protocol as rp
from samdesk_runtime.runner import GraphRunner
from samdesk_ui import runner_view
from samdesk_ui.runner_view import (
    NOT_RESPONDING,
    NOT_RUNNING,
    REDIS_DOWN,
    RemoteBindingError,
    RunnerBinding,
    RunnerLink,
    describe_reply,
)

from conftest import CLOSED_REDIS_URL, wait_for


def record(member_id: str, node_name: str, **extra: Any) -> dict[str, Any]:
    return {"type": "samdesk", "member_id": member_id, "node_name": node_name, "position": [0.0, 0.0], **extra}


PULSE_GRAPH = {
    "members": {"p1": record("p1", "Pulse", parameters={"TIMER_ON": "0", "TIMER_SEC": "1"})},
    "connections": [],
}


@pytest.fixture
def graphs(tmp_path) -> Path:
    path = tmp_path / "graphs"
    path.mkdir()
    return path


@pytest.fixture
def run_graph(redis_client, graphs):
    made: list[tuple[GraphRunner, threading.Thread]] = []

    def start(name: str, document: dict = PULSE_GRAPH) -> GraphRunner:
        (graphs / f"{name}.json").write_text(json.dumps(document), encoding="utf-8")
        runner = GraphRunner(
            name,
            runner_id=uuid.uuid4().hex,
            redis_url=os.environ["REDIS_URL"],
            graphs_root=graphs,
            supervisor_grace=None,
            hard_exit=False,
            heartbeat_interval=0.5,
        )
        runner.open()
        thread = threading.Thread(target=runner.serve, daemon=True)
        thread.start()
        made.append((runner, thread))
        return runner

    yield start
    for runner, thread in made:
        runner.scheduler.stop()
        thread.join(timeout=5)
        runner.close()


@pytest.fixture
def links():
    made: list[RunnerLink] = []

    def make(graph: str, **kwargs: Any) -> RunnerLink:
        link = RunnerLink(graph, **kwargs).start()
        made.append(link)
        return link

    yield make
    for link in made:
        link.close()


def drain_until(link: RunnerLink, predicate, timeout: float = 10.0) -> list[tuple]:
    """Drain the link (as the frame does) until ``predicate(updates_so_far)`` holds."""
    seen: list[tuple] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        seen.extend(link.drain())
        if predicate(seen):
            return seen
        time.sleep(0.02)
    seen.extend(link.drain())
    assert predicate(seen), seen
    return seen


def request_lengths(client, graph: str) -> dict[str, int]:
    keys = [rp.design_stream(graph), rp.action_stream(graph), rp.control_stream(graph), rp.LIFECYCLE_STREAM]
    return {key: int(client.xlen(key)) if client.exists(key) else 0 for key in keys}


def test_attach_reads_cursor_snapshot_then_tail(redis_client, run_graph, links) -> None:
    run_graph("alpha")
    before = request_lengths(redis_client, "alpha")
    link = links("alpha")
    updates = drain_until(link, lambda seen: any(u[0] == "attached" for u in seen))
    attached = next(u for u in updates if u[0] == "attached")[1]
    assert set(attached.document["members"]) == {"p1"}
    snap = link.snapshot("p1")
    assert snap["status"] == rp.MEMBER_OK and snap["state"]["pulses"] == 0
    assert link.liveness == rp.GRAPH_RUNNING
    # Attaching and closing write nothing on any request stream.
    link.close()
    assert request_lengths(redis_client, "alpha") == before


def test_actions_are_requests_in_order_and_member_events_update_the_snapshot(
    redis_client, run_graph, links
) -> None:
    run_graph("alpha")
    link = links("alpha")
    drain_until(link, lambda seen: link.document is not None)
    version = link.version("p1")
    replies: list[rp.Reply] = []
    link.call_action("p1", "set_timer", {"on": False, "seconds": 7.0}, replies.append)
    link.call_action("p1", "PULSE", None, replies.append)
    link.call_action("p1", "PULSE", None, replies.append)
    assert link.busy()
    drain_until(link, lambda _seen: len(replies) == 3 and not link.busy())
    assert all(reply.ok for reply in replies), replies
    assert wait_for(lambda: (link.snapshot("p1") or {}).get("state", {}).get("pulses") == 2, 5)
    assert link.snapshot("p1")["state"]["seconds"] == 7.0
    assert link.version("p1") > version


def test_a_design_command_arrives_as_a_design_update(redis_client, run_graph, links) -> None:
    run_graph("alpha")
    link = links("alpha")
    drain_until(link, lambda seen: link.document is not None)
    replies: list[rp.Reply] = []
    link.design(rp.design_add_member("alpha", record("p2", "Pulse"), sender="test"), replies.append)
    updates = drain_until(
        link, lambda seen: any(u[0] == "design" and "p2" in u[1].document["members"] for u in seen)
    )
    assert replies and replies[0].ok and replies[0].result["changed"] is True
    assert link.expected_rev == replies[0].result["rev"]
    assert wait_for(lambda: link.snapshot("p2") is not None, 5)
    drain_until(link, lambda _seen: link.idle())
    assert any(u[0] == "design" for u in updates)


def test_liveness_not_running_not_responding_and_detached(redis_client, run_graph, links) -> None:
    link = links("ghost")
    drain_until(link, lambda _seen: link.liveness == NOT_RUNNING)
    assert link.document is None
    redis_client.sadd(rp.GRAPHS_KEY, "ghost")
    drain_until(link, lambda _seen: link.liveness == NOT_RESPONDING)

    runner = run_graph("alpha")
    viewer = links("alpha")
    drain_until(viewer, lambda seen: viewer.document is not None)
    # A stopped runner deletes its state: the viewer detaches and says so.
    runner.scheduler.stop()
    runner.close()
    redis_client.delete(rp.state_key("alpha"), rp.heartbeat_key("alpha"), rp.member_key("alpha", "p1"))
    updates = drain_until(viewer, lambda seen: any(u[0] == "detached" for u in seen))
    assert viewer.document is None and viewer.snapshot("p1") is None
    assert any(u == ("liveness", NOT_RUNNING, "this graph is not in the running set") for u in updates)


def test_redis_down_is_reported(links) -> None:
    link = links("alpha", redis_url=CLOSED_REDIS_URL)
    drain_until(link, lambda _seen: link.liveness == REDIS_DOWN, timeout=15)
    replies: list[rp.Reply] = []
    link.call_action("p1", "PULSE", None, replies.append)
    drain_until(link, lambda _seen: bool(replies), timeout=15)
    assert replies[0].error == rp.E_REDIS_DOWN
    assert "not sent" in describe_reply("Pulse PULSE", replies[0])


# --- the binding -------------------------------------------------------------------


def _pulse_model():
    from pulse_model import PulseModel

    return PulseModel


def test_the_binding_offers_the_view_surface_from_the_snapshot(redis_client, run_graph, links) -> None:
    run_graph("alpha")
    said: list[str] = []
    link = links("alpha", report=lambda text, _tone: said.append(text))
    drain_until(link, lambda seen: link.document is not None)
    drawn: list[dict] = []
    frames: list[float] = []
    binding = RunnerBinding(
        _pulse_model(),
        link=link,
        tag_prefix="samdesk::p1",
        render=drawn.append,
        frame=frames.append,
        dispatcher=object(),  # local-only options are accepted and ignored
    )
    assert binding.remote and binding.member_id == "p1"
    assert binding.state()["pulses"] == 0
    assert float(binding.parameters()["TIMER_SEC"]) == 1.0
    close = binding.attach()
    assert drawn and drawn[-1]["pulses"] == 0  # drawn at once, as a hosted model starts
    # Names and arguments are checked here, before anything is sent.
    with pytest.raises(ActionError):
        binding.call("NO_SUCH_ACTION")
    with pytest.raises(ActionError):
        binding.call("set_timer", {"on": True})
    assert binding.call("PULSE") is None
    assert binding.busy()
    # Render is held back while the request is in flight (echo suppression).
    held = len(drawn)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (binding.busy() or drawn[-1]["pulses"] != 1):
        link.drain()
        binding.evaluate(0.016)
        if binding.busy():
            assert len(drawn) == held
        time.sleep(0.02)
    assert drawn[-1]["pulses"] == 1
    assert frames, "the view's frame hook runs every evaluate"
    # Model methods are the runner's; values a view sets stay local.
    assert binding.model.pulses == 1
    assert binding.model.timer_on is False
    with pytest.raises(RemoteBindingError):
        binding.model.pulse()
    binding.model.io = "kept here"
    assert binding.model.io == "kept here"
    with pytest.raises(RemoteBindingError):
        binding.poke(lambda model: None)
    assert binding.runner_owned() is False and binding.passive_reason() == ""
    close()
    assert binding.closed


def test_a_refused_request_goes_to_the_status_line(redis_client, run_graph, links) -> None:
    run_graph("alpha")
    said: list[str] = []
    link = links("alpha", report=lambda text, _tone: said.append(text))
    drain_until(link, lambda seen: link.document is not None)
    binding = RunnerBinding(_pulse_model(), link=link, tag_prefix="samdesk::nobody")
    binding.call("PULSE")
    drain_until(link, lambda _seen: bool(said))
    assert said[0].startswith("Pulse PULSE refused: unknown_member")


def test_state_aliases_read_older_names() -> None:
    class Fake:
        node_name = "Fake"
        pins = ()
        actions = ()
        inputs = ()
        CONSTANT = 3

        @staticmethod
        def find(name):
            return None

    binding = RunnerBinding(Fake, link=None, tag_prefix="samdesk::x")
    binding.state = lambda: {"conn": "connected", "mode": "command"}  # type: ignore[method-assign]
    assert binding.model._conn_phase == "connected"
    assert binding.model._mode == "command"
    assert binding.model.CONSTANT == 3
    with pytest.raises(AttributeError):
        _ = binding.model.unknown_thing
    assert runner_view.current_link() is None
