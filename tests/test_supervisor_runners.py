"""The Supervisor manages graph runners (#497, runner.md Lifecycle / Back-end
requests / Heartbeat, orphans).

Real Redis (the fenced test port) and real child processes. The runner is
``tests/runner_stub.py``, which speaks only the heartbeat, control, and
back-end parts of the protocol; the real ``samdesk_runtime.runner`` is #496.
Back-ends are the ``Sleeper`` type from the other Supervisor tests.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from samdesk_contracts import BeSpec
from samdesk_contracts.node_runtime import pid_is_alive
from samdesk_contracts.runner import protocol as rp
from samdesk_contracts.supervisor_client import RUNNINGNODES_PREFIX
from samdesk_engine.supervisor import Supervisor
from samdesk_engine.supervisor.redis_bus import this_host
from samdesk_engine.supervisor.running_set import RunningSet, parse_running
from samdesk_engine.supervisor.runners import (
    RESTARTING,
    RestartPolicy,
    default_runner_command,
)

STUB = Path(__file__).with_name("runner_stub.py")
SLEEPER = [sys.executable, "-c", "import time; time.sleep(120)"]


def stub_command(graph: str) -> list[str]:
    return [sys.executable, str(STUB), "--graph", graph]


def _wait(predicate, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return bool(predicate())


def await_reply(client, request_id: str, timeout: float = 20.0) -> rp.Reply:
    key = rp.reply_key(request_id)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        got = client.xread({key: "0"}, count=1, block=500)
        for _s, entries in got or ():
            client.delete(key)
            return rp.parse_reply(entries[0][1])
    return rp.timeout_reply(request_id)


def ask(client, request: rp.Request, timeout: float = 20.0) -> rp.Reply:
    client.xadd(request.stream, request.fields(), maxlen=rp.STREAM_MAXLEN, approximate=True)
    return await_reply(client, request.id, timeout)


def write_graph(graphs: Path, name: str) -> Path:
    path = graphs / f"{name}.json"
    path.write_text(json.dumps({"members": {}, "connections": []}), encoding="utf-8")
    return path


def heartbeat(client, graph: str) -> dict:
    return client.hgetall(rp.heartbeat_key(graph)) or {}


def backend_hashes(client) -> list[dict]:
    return [client.hgetall(k) for k in client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*")]


def ensures(client, graph: str) -> list[dict]:
    return [json.loads(x) for x in client.lrange(f"STUBTEST:ENSURE:{graph}", 0, -1)]


def row(supervisor: Supervisor, graph: str) -> dict:
    for item in supervisor.runner_status():
        if item["graph"] == graph:
            return item
    return {}


@pytest.fixture
def sleeper_backend(monkeypatch):
    spec = BeSpec(name="Sleeper", argv=list(SLEEPER))
    monkeypatch.setattr(
        "samdesk_engine.supervisor.executor.discover_backends", lambda: {"Sleeper": spec}
    )
    return spec


@pytest.fixture
def graphs(tmp_path) -> Path:
    path = tmp_path / "graphs"
    path.mkdir()
    return path


@pytest.fixture
def make_supervisor(redis_client, graphs, sleeper_backend):
    made: list[Supervisor] = []

    def make(**overrides) -> Supervisor:
        options = dict(
            graphs_dir=graphs,
            running_file=graphs / "RUNNING",
            runner_command=stub_command,
            runner_stop_grace=5.0,
            runner_heartbeat_grace=10.0,
            runner_monitor_interval=0.1,
            restart_policy=RestartPolicy(
                backoff_base=0.1, backoff_max=0.5, max_restarts=3, stable_seconds=60
            ),
        )
        options.update(overrides)
        supervisor = Supervisor(**options)
        made.append(supervisor)
        assert supervisor.start()
        assert supervisor.wait_ready(20)
        return supervisor

    yield make
    for supervisor in made:
        supervisor.stop()


@pytest.fixture
def spawned():
    procs: list[subprocess.Popen] = []

    def start() -> subprocess.Popen:
        proc = subprocess.Popen(SLEEPER)
        procs.append(proc)
        return proc

    yield start
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


# --- no Redis -----------------------------------------------------------------


def test_running_set_file_round_trip(tmp_path) -> None:
    path = tmp_path / "graphs" / "RUNNING"
    names = RunningSet(path)
    assert names.load() == []
    assert names.add("beta") and names.add("alpha")
    assert not names.add("alpha")
    assert path.read_text(encoding="utf-8") == "alpha\nbeta\n"
    assert names.remove("beta") and not names.remove("beta")
    assert RunningSet(path).load() == ["alpha"]
    # Comments, blanks, duplicates and names the protocol refuses are skipped.
    assert parse_running("# c\n\nalpha\nalpha\nbad:name\n  gamma  \n") == ["alpha", "gamma"]


def test_restart_backoff_and_default_command() -> None:
    policy = RestartPolicy(backoff_base=1.0, backoff_max=30.0)
    assert [policy.delay(n) for n in (1, 2, 3, 4, 5, 6, 7)] == [1, 2, 4, 8, 16, 30, 30]
    assert default_runner_command("my graph")[1:] == [
        "-m",
        "samdesk_runtime.runner",
        "--graph",
        "my graph",
    ]


# --- lifecycle ----------------------------------------------------------------


def test_start_stop_reload(redis_client, make_supervisor, graphs) -> None:
    write_graph(graphs, "alpha")
    supervisor = make_supervisor()

    started = ask(redis_client, rp.lifecycle_start("alpha", sender="canvas"))
    assert started.ok, started
    runner_id, pid = started.result["runner_id"], started.result["pid"]
    assert started.result["started"] is True
    assert len(runner_id) == 32
    assert _wait(lambda: heartbeat(redis_client, "alpha").get("runner_id") == runner_id)
    # Not always ``pid``: a Windows venv python.exe is a launcher whose child is
    # the interpreter. Both are in the runner's Job Object.
    assert pid_is_alive(int(heartbeat(redis_client, "alpha")["pid"]))
    assert (graphs / "RUNNING").read_text(encoding="utf-8") == "alpha\n"
    assert redis_client.smembers(rp.GRAPHS_KEY) == {"alpha"}
    log_path = Path(row(supervisor, "alpha")["log_path"])
    assert log_path.name == "runner-alpha.md" and log_path.is_file()

    # A repeat start is idempotent.
    again = ask(redis_client, rp.lifecycle_start("alpha"))
    assert again.ok and again.result == {"runner_id": runner_id, "pid": pid, "started": False}

    reloaded = ask(redis_client, rp.lifecycle_reload("alpha"))
    assert reloaded.ok, reloaded
    assert reloaded.result == {"members": 1, "errors": 0}
    assert row(supervisor, "alpha")["pid"] == pid

    stopped = ask(redis_client, rp.lifecycle_stop("alpha"))
    assert stopped.ok and stopped.result == {"stopped": True}
    assert _wait(lambda: not pid_is_alive(pid), 5)
    for key in (rp.heartbeat_key("alpha"), rp.state_key("alpha"), rp.member_key("alpha", "m1")):
        assert not redis_client.exists(key), key
    assert (graphs / "RUNNING").read_text(encoding="utf-8") == ""
    assert not redis_client.exists(rp.GRAPHS_KEY)
    assert row(supervisor, "alpha") == {}

    again = ask(redis_client, rp.lifecycle_stop("alpha"))
    assert again.ok and again.result == {"stopped": False}
    missing = ask(redis_client, rp.lifecycle_reload("alpha"))
    assert not missing.ok and missing.error == rp.E_NOT_RUNNING


def test_start_needs_a_graph_file_unless_create(redis_client, make_supervisor, graphs) -> None:
    make_supervisor()
    refused = ask(redis_client, rp.lifecycle_start("nope"))
    assert not refused.ok and refused.error == rp.E_UNKNOWN_GRAPH
    assert not (graphs / "RUNNING").exists()

    created = ask(redis_client, rp.lifecycle_start("fresh", create=True))
    assert created.ok and created.result["started"] is True
    assert json.loads((graphs / "fresh.json").read_text(encoding="utf-8")) == {
        "members": {},
        "connections": [],
    }
    assert _wait(lambda: heartbeat(redis_client, "fresh").get("status") == rp.GRAPH_RUNNING)


def test_stop_stops_the_graphs_backends(redis_client, make_supervisor, graphs, monkeypatch) -> None:
    monkeypatch.setenv("STUB_ENSURE", "m1:Sleeper")
    write_graph(graphs, "alpha")
    make_supervisor()
    assert ask(redis_client, rp.lifecycle_start("alpha")).ok
    assert _wait(lambda: len(ensures(redis_client, "alpha")) == 1)
    (first,) = ensures(redis_client, "alpha")
    assert first["ok"] and first["result"]["launched"] is True
    (backend,) = backend_hashes(redis_client)
    assert backend["unique_id"] == first["result"]["unique_id"]
    backend_pid = int(backend["PID"])

    stopped = ask(redis_client, rp.lifecycle_stop("alpha"))
    assert stopped.ok
    assert _wait(lambda: not pid_is_alive(backend_pid), 10)
    assert backend_hashes(redis_client) == []


def test_stop_forgets_kept_state_only_when_asked(redis_client, make_supervisor, graphs) -> None:
    write_graph(graphs, "alpha")
    make_supervisor()
    assert ask(redis_client, rp.lifecycle_start("alpha")).ok
    assert _wait(lambda: heartbeat(redis_client, "alpha").get("status") == rp.GRAPH_RUNNING)
    kept = rp.kept_key("alpha", "m1")
    other = rp.kept_key("alphabet", "m1")
    redis_client.hset(kept, mapping={"x": "1"})
    redis_client.hset(other, mapping={"x": "1"})
    assert ask(redis_client, rp.lifecycle_stop("alpha")).ok
    assert redis_client.exists(kept)
    assert ask(redis_client, rp.lifecycle_start("alpha")).ok
    order = "o-held"
    redis_client.hset(f"WORK:{order}", mapping={"order_id": order, "held_by": "alpha:m1"})
    assert ask(redis_client, rp.lifecycle_stop("alpha", forget=True)).ok
    assert not redis_client.exists(kept)
    assert not redis_client.hget(f"WORK:{order}", "held_by")
    assert redis_client.exists(other)  # another graph whose name starts the same


def test_a_new_graph_under_an_old_name_inherits_no_kept_state(redis_client, make_supervisor, graphs) -> None:
    make_supervisor()
    stale = rp.kept_key("brandnew", "m1")
    redis_client.hset(stale, mapping={"x": "1"})
    assert ask(redis_client, rp.lifecycle_start("brandnew", create=True)).ok
    assert not redis_client.exists(stale)


def test_reload_serves_the_runners_ensures_while_it_waits(
    redis_client, make_supervisor, graphs, monkeypatch
) -> None:
    """The runner re-ensures its back-ends before it answers reload; the
    back-end thread serves them while the lifecycle thread waits."""
    monkeypatch.setenv("STUB_ENSURE", "m1:Sleeper")
    write_graph(graphs, "alpha")
    make_supervisor()
    assert ask(redis_client, rp.lifecycle_start("alpha")).ok
    assert _wait(lambda: len(ensures(redis_client, "alpha")) == 1)
    started = time.monotonic()
    reloaded = ask(redis_client, rp.lifecycle_reload("alpha"))
    assert reloaded.ok, reloaded
    assert time.monotonic() - started < 5
    first, second = ensures(redis_client, "alpha")
    # Back-ends are kept over a reload: the same process.
    assert second["ok"] and second["result"]["launched"] is False
    assert second["result"]["unique_id"] == first["result"]["unique_id"]
    assert len(backend_hashes(redis_client)) == 1


# --- crashes ------------------------------------------------------------------


def test_runner_crash_kills_its_tree_keeps_backends_and_restarts(
    redis_client, make_supervisor, graphs, monkeypatch
) -> None:
    monkeypatch.setenv("STUB_ENSURE", "m1:Sleeper")
    monkeypatch.setenv("STUB_CHILD", "1")
    write_graph(graphs, "alpha")
    supervisor = make_supervisor(
        restart_policy=RestartPolicy(backoff_base=2.0, backoff_max=2.0, max_restarts=3)
    )
    started = ask(redis_client, rp.lifecycle_start("alpha"))
    assert started.ok
    runner_pid, runner_id = started.result["pid"], started.result["runner_id"]
    assert _wait(lambda: len(ensures(redis_client, "alpha")) == 1)
    uid = ensures(redis_client, "alpha")[0]["result"]["unique_id"]
    (backend,) = backend_hashes(redis_client)
    backend_pid = int(backend["PID"])
    child_pid = int(redis_client.get("STUBTEST:CHILD:alpha"))
    assert pid_is_alive(child_pid)

    # The runner dies on its own (not through the Supervisor).
    os.kill(runner_pid, signal.SIGTERM)

    # Its process tree goes with it: no orphaned grandchild.
    assert _wait(lambda: not pid_is_alive(child_pid), 10)
    assert _wait(lambda: row(supervisor, "alpha").get("status") == RESTARTING, 10)
    # The dead runner's heartbeat is gone; member hashes stay for restore.
    assert not redis_client.exists(rp.heartbeat_key("alpha"))
    assert redis_client.exists(rp.member_key("alpha", "m1"))
    # Still in the running set, and its back-end is kept.
    assert redis_client.smembers(rp.GRAPHS_KEY) == {"alpha"}
    assert pid_is_alive(backend_pid)

    # A new runner starts after the backoff and finds the back-end running.
    assert _wait(
        lambda: heartbeat(redis_client, "alpha").get("runner_id") not in (None, runner_id), 15
    )
    assert _wait(lambda: len(ensures(redis_client, "alpha")) == 2)
    second = ensures(redis_client, "alpha")[1]
    assert second["ok"] and second["result"] == {"unique_id": uid, "launched": False}
    assert pid_is_alive(backend_pid)
    assert row(supervisor, "alpha")["restarts"] == 1


def test_repeated_crashes_give_up_as_failed_and_keep_backends(
    redis_client, make_supervisor, graphs
) -> None:
    write_graph(graphs, "alpha")
    attempts: list[str] = []

    def crasher(graph: str) -> list[str]:
        attempts.append(graph)
        return [sys.executable, "-c", "import sys; sys.exit(3)"]

    supervisor = make_supervisor(
        runner_command=crasher,
        restart_policy=RestartPolicy(backoff_base=0.05, backoff_max=0.1, max_restarts=2),
    )
    assert ask(redis_client, rp.lifecycle_start("alpha")).ok
    # A back-end the graph asked for (sent here as the runner would).
    ensured = ask(redis_client, rp.backend_ensure("alpha", "m1", "Sleeper", {}))
    assert ensured.ok, ensured
    assert _wait(lambda: row(supervisor, "alpha").get("status") == rp.GRAPH_FAILED, 15)
    assert len(attempts) == 3  # the start and two restarts
    status = row(supervisor, "alpha")
    assert "3 times" in status["detail"]
    assert status["backends"][0]["alive"] is True
    assert len(backend_hashes(redis_client)) == 1
    events = [rp.parse_event(f) for _id, f in redis_client.xrange(rp.events_stream("alpha"))]
    assert events[-1].type == rp.EV_STATUS and events[-1].body["status"] == rp.GRAPH_FAILED
    # Still in the running set: the next boot (or a start) tries again.
    assert (graphs / "RUNNING").read_text(encoding="utf-8") == "alpha\n"

    retried = ask(redis_client, rp.lifecycle_start("alpha"))
    assert retried.ok and retried.result["started"] is True
    assert len(attempts) == 4


def test_a_hung_runner_without_heartbeat_is_killed(redis_client, make_supervisor, graphs) -> None:
    write_graph(graphs, "alpha")
    supervisor = make_supervisor(
        runner_command=lambda graph: list(SLEEPER),
        runner_heartbeat_grace=0.5,
        restart_policy=RestartPolicy(backoff_base=0.05, backoff_max=0.1, max_restarts=1),
    )
    started = ask(redis_client, rp.lifecycle_start("alpha"))
    assert started.ok
    assert _wait(lambda: row(supervisor, "alpha").get("status") == rp.GRAPH_FAILED, 15)
    assert not pid_is_alive(started.result["pid"])
    assert "hung" in row(supervisor, "alpha")["detail"]


# --- boot, shutdown, cleanup ---------------------------------------------------


def test_running_set_survives_an_engine_restart(redis_client, make_supervisor, graphs) -> None:
    write_graph(graphs, "alpha")
    write_graph(graphs, "beta")
    first = make_supervisor()
    a = ask(redis_client, rp.lifecycle_start("alpha"))
    b = ask(redis_client, rp.lifecycle_start("beta"))
    assert a.ok and b.ok
    assert _wait(lambda: heartbeat(redis_client, "beta").get("runner_id") == b.result["runner_id"])

    first.stop()  # Engine shutdown
    assert _wait(lambda: not pid_is_alive(a.result["pid"]) and not pid_is_alive(b.result["pid"]), 10)
    assert not redis_client.exists(rp.GRAPHS_KEY)
    assert not redis_client.exists(rp.heartbeat_key("alpha"))
    assert (graphs / "RUNNING").read_text(encoding="utf-8") == "alpha\nbeta\n"

    second = make_supervisor()  # the next Engine boots the set
    assert redis_client.smembers(rp.GRAPHS_KEY) == {"alpha", "beta"}
    for graph, old in (("alpha", a), ("beta", b)):
        assert _wait(
            lambda g=graph, o=old: heartbeat(redis_client, g).get("runner_id")
            not in (None, o.result["runner_id"])
        )
    assert {r["graph"] for r in second.runner_status() if r["alive"]} == {"alpha", "beta"}


def test_boot_marks_a_graph_with_no_file_failed(redis_client, make_supervisor, graphs) -> None:
    (graphs / "RUNNING").write_text("gone\n", encoding="utf-8")
    supervisor = make_supervisor()
    status = row(supervisor, "gone")
    assert status["status"] == rp.GRAPH_FAILED and "missing" in status["detail"]
    assert redis_client.smembers(rp.GRAPHS_KEY) == {"gone"}


def test_start_up_cleanup_kills_runner_orphans_and_drops_their_keys(
    redis_client, make_supervisor, spawned
) -> None:
    orphan = spawned()
    bystander = spawned()
    host = this_host()
    for graph, pid, where in (("ghost", orphan.pid, host), ("far", bystander.pid, "some-other-host")):
        redis_client.hset(
            rp.heartbeat_key(graph),
            mapping=rp.Heartbeat(graph, "f" * 32, pid, where, rp.GRAPH_RUNNING, "2026-01-01T00:00:00+00:00").fields(),
        )
    redis_client.hset(rp.state_key("ghost"), mapping={"v": "1", "graph": "ghost"})
    redis_client.hset(rp.member_key("ghost", "m1"), mapping={"v": "1"})
    redis_client.sadd(rp.GRAPHS_KEY, "ghost")

    make_supervisor()
    assert not list(redis_client.scan_iter(match="RUNNER:HB:*"))
    assert not list(redis_client.scan_iter(match="RUNNER:STATE:*"))
    assert not list(redis_client.scan_iter(match="RUNNER:MEMBER:*"))
    assert not redis_client.exists(rp.GRAPHS_KEY)
    assert _wait(lambda: orphan.poll() is not None, 10)
    # Another host's pid means nothing here.
    assert bystander.poll() is None


# --- requests -------------------------------------------------------------------


def test_expired_requests_are_not_executed(redis_client, make_supervisor, graphs) -> None:
    write_graph(graphs, "alpha")
    write_graph(graphs, "beta")
    (graphs / "RUNNING").write_text("alpha\n", encoding="utf-8")
    # Requests whose deadline passed long ago (entry id time 1 s after the epoch).
    start = rp.lifecycle_start("beta", timeout_ms=30_000)
    ensure = rp.backend_ensure("alpha", "m1", "Sleeper", {})
    redis_client.xadd(start.stream, start.fields(), id="1000-0")
    redis_client.xadd(ensure.stream, ensure.fields(), id="1000-0")

    supervisor = make_supervisor()
    for request in (start, ensure):
        reply = await_reply(redis_client, request.id)
        assert not reply.ok and reply.error == rp.E_EXPIRED, reply
    assert "beta" not in (graphs / "RUNNING").read_text(encoding="utf-8")
    assert row(supervisor, "beta") == {}
    assert backend_hashes(redis_client) == []
    # Acknowledged: nothing pending.
    for stream in (rp.LIFECYCLE_STREAM, rp.BACKEND_STREAM):
        assert redis_client.xpending(stream, rp.SUPERVISOR_GROUP)["pending"] == 0


def test_malformed_requests_get_an_error_reply(redis_client, make_supervisor) -> None:
    make_supervisor()
    request = rp.lifecycle_start("alpha")
    fields = dict(request.fields(), v="2")
    redis_client.xadd(rp.LIFECYCLE_STREAM, fields)
    reply = await_reply(redis_client, request.id)
    assert not reply.ok and reply.error == rp.E_BAD_VERSION
    bad = rp.backend_release("alpha", "m1")
    redis_client.xadd(rp.BACKEND_STREAM, dict(bad.fields(), member_id="has space"))
    reply = await_reply(redis_client, bad.id)
    assert not reply.ok and reply.error == rp.E_BAD_REQUEST


def test_a_member_id_cannot_run_in_two_graphs(redis_client, make_supervisor, graphs) -> None:
    write_graph(graphs, "alpha")
    write_graph(graphs, "beta")
    make_supervisor()
    assert ask(redis_client, rp.lifecycle_start("alpha")).ok
    assert ask(redis_client, rp.lifecycle_start("beta")).ok

    first = ask(redis_client, rp.backend_ensure("alpha", "m1", "Sleeper", {}))
    assert first.ok and first.result["launched"] is True
    clash = ask(redis_client, rp.backend_ensure("beta", "m1", "Sleeper", {}))
    assert not clash.ok and clash.error == rp.E_CONFLICT and "alpha" in clash.detail
    repeat = ask(redis_client, rp.backend_ensure("alpha", "m1", "Sleeper", {}))
    assert repeat.ok and repeat.result == {"unique_id": first.result["unique_id"], "launched": False}

    released = ask(redis_client, rp.backend_release("alpha", "m1"))
    assert released.ok and released.result == {"stopped": 1}
    assert ask(redis_client, rp.backend_release("alpha", "m1")).result == {"stopped": 0}
    moved = ask(redis_client, rp.backend_ensure("beta", "m1", "Sleeper", {}))
    assert moved.ok and moved.result["launched"] is True

    outsider = ask(redis_client, rp.backend_ensure("gamma", "m2", "Sleeper", {}))
    assert not outsider.ok and outsider.error == rp.E_UNKNOWN_GRAPH
    unknown = ask(redis_client, rp.backend_ensure("alpha", "m3", "NoSuchNode", {}))
    assert not unknown.ok and unknown.error == rp.E_FAILED


def test_supervisor_status_lists_runners(redis_client, make_supervisor, graphs, monkeypatch) -> None:
    from samdesk_engine.mcp.workspace import Workspace

    monkeypatch.setenv("STUB_ENSURE", "m1:Sleeper")
    write_graph(graphs, "alpha")
    supervisor = make_supervisor()
    started = ask(redis_client, rp.lifecycle_start("alpha"))
    assert _wait(lambda: len(ensures(redis_client, "alpha")) == 1)
    # The status follows the runner's heartbeat (``starting`` first).
    assert _wait(lambda: row(supervisor, "alpha").get("status") == rp.GRAPH_RUNNING)
    status = row(supervisor, "alpha")
    assert status["heartbeat_age_seconds"] is not None
    assert status["pid"] == started.result["pid"]
    assert status["alive"] is True and status["status"] == rp.GRAPH_RUNNING
    assert isinstance(status["uptime_seconds"], int)
    assert status["heartbeat_age_seconds"] < 15
    assert [(b["member_id"], b["endpoint"], b["alive"]) for b in status["backends"]] == [
        ("m1", "Sleeper", True)
    ]

    fake = SimpleNamespace(
        engine=SimpleNamespace(supervisor=supervisor),
        _runners_from_redis=Workspace._runners_from_redis,
    )
    report = Workspace.supervisor_status(fake)
    assert [r["graph"] for r in report["runners"]] == ["alpha"]
    # A standby Engine reads what Redis shows.
    standby = SimpleNamespace(
        engine=SimpleNamespace(supervisor=None),
        _runners_from_redis=Workspace._runners_from_redis,
    )
    report = Workspace.supervisor_status(standby)
    assert report["redis"] == "ok"
    (seen,) = report["runners"]
    assert seen["graph"] == "alpha" and seen["alive"]
    assert seen["pid"] == int(heartbeat(redis_client, "alpha")["pid"])
