"""Supervisor keeps one process per (backend type, member), and adopts nothing."""

from __future__ import annotations

import fnmatch

import pytest
from samdesk_contracts import BeSpec
from samdesk_contracts.node_runtime import heartbeat_key
from samdesk_contracts.supervisor_client import (
    KILLREQUEST_STREAM,
    LAUNCHREQUEST_STREAM,
    running_nodes_key,
)
from samdesk_engine.supervisor.executor import ExecutionEngine, NodeKillError
from samdesk_engine.supervisor.process_registry import ManagedProcess
from samdesk_engine.supervisor.stream_server import iter_control_messages


class _Proc:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._code: int | None = None

    def poll(self) -> int | None:
        return self._code

    def terminate(self) -> None:
        self._code = 0

    def kill(self) -> None:
        self._code = -9

    def wait(self, timeout: float | None = None) -> int | None:
        return self._code


class _Redis:
    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.ever_set: list[str] = []

    def hset(self, key: str, mapping: dict | None = None, **_kwargs: object) -> None:
        self.hashes[key] = {str(k): str(v) for k, v in (mapping or {}).items()}

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    def exists(self, key: str) -> int:
        return 1 if key in self.hashes else 0

    def delete(self, *keys: str) -> None:
        for key in keys:
            self.hashes.pop(key, None)

    def set(self, key: str, value: str, **_kwargs: object) -> None:
        self.hashes[key] = {"value": value}
        # Every key ever set, including flags a later stop cleared again.
        self.ever_set.append(key)

    def scan_iter(self, match: str = "*", count: int = 100):
        for key in list(self.hashes):
            if fnmatch.fnmatch(key, match):
                yield key


def _engine(monkeypatch, client: _Redis) -> tuple[ExecutionEngine, list[str]]:
    monkeypatch.setattr("samdesk_engine.supervisor.executor.discover_backends", lambda: {})
    launched: list[str] = []

    def fake_launch(spec: BeSpec, *, unique_id: str, parameters: str = "") -> ManagedProcess:
        launched.append(spec.name)
        return ManagedProcess(
            unique_id=unique_id,
            node_endpoint=spec.name,
            parameters=parameters,
            command=list(spec.argv),
            cwd="",
            process=_Proc(pid=1000 + len(launched)),
            log_path="",
        )

    monkeypatch.setattr("samdesk_engine.supervisor.executor.launch_spec", fake_launch)
    engine = ExecutionEngine(client)
    engine._backends["CursorCloudFactory"] = BeSpec(
        name="CursorCloudFactory", argv=["python", "-c", "pass"]
    )
    engine._backends["CursorRemoteFactory"] = BeSpec(
        name="CursorRemoteFactory", argv=["python", "-c", "pass"]
    )
    return engine, launched


def test_second_launch_for_the_same_member_keeps_the_first(monkeypatch) -> None:
    engine, launched = _engine(monkeypatch, _Redis())
    first = engine.launch("CursorCloudFactory", parameters='{"MEMBER_ID":"a"}')
    second = engine.launch("CursorCloudFactory", parameters='{"MEMBER_ID":"a"}')
    assert second == first
    assert launched == ["CursorCloudFactory"]


def test_another_member_of_the_same_type_gets_its_own_process(monkeypatch) -> None:
    """Two factory nodes on one board: each listens on its own WORK:<member>."""
    engine, launched = _engine(monkeypatch, _Redis())
    first = engine.launch("CursorCloudFactory", parameters='{"MEMBER_ID":"a"}')
    second = engine.launch("CursorCloudFactory", parameters='{"MEMBER_ID":"b"}')
    assert second != first
    assert launched == ["CursorCloudFactory", "CursorCloudFactory"]


def test_a_hash_from_an_earlier_engine_is_not_adopted(monkeypatch) -> None:
    """The Supervisor lives and dies with its Engine. A running hash it did not
    launch (the start-up sweep normally removes it) never stands in for a BE."""
    client = _Redis()
    engine, launched = _engine(monkeypatch, client)
    uid = "already-running"
    client.hset(
        running_nodes_key(uid),
        mapping={
            "node_endpoint": "CursorCloudFactory",
            "unique_id": uid,
            "parameters": '{"MEMBER_ID":"a"}',
            "PID": "4242",
            "status": "running",
        },
    )
    client.hset(heartbeat_key(uid), mapping={"unique_id": uid, "pid": "4242"})
    assert engine.launch("CursorCloudFactory", parameters='{"MEMBER_ID":"a"}') != uid
    assert engine.launch("CursorCloudFactory", parameters='{"MEMBER_ID":"b"}') != uid
    assert launched == ["CursorCloudFactory", "CursorCloudFactory"]


def test_a_different_backend_type_still_starts(monkeypatch) -> None:
    engine, launched = _engine(monkeypatch, _Redis())
    factory = engine.launch("CursorCloudFactory")
    remote = engine.launch("CursorRemoteFactory")
    assert factory != remote
    assert launched == ["CursorCloudFactory", "CursorRemoteFactory"]


def test_a_dead_process_does_not_block_the_next_launch(monkeypatch) -> None:
    client = _Redis()
    engine, launched = _engine(monkeypatch, client)
    first = engine.launch("CursorCloudFactory")
    entry = engine.registry.get(first)
    assert entry is not None
    entry.process.terminate()
    # Heartbeat can outlive the process. A dead registry entry must not count.
    client.hset(heartbeat_key(first), mapping={"unique_id": first, "pid": "1"})
    second = engine.launch("CursorCloudFactory")
    assert second != first
    assert launched == ["CursorCloudFactory", "CursorCloudFactory"]


def test_a_heartbeat_from_an_earlier_engine_does_not_block_a_launch(monkeypatch) -> None:
    client = _Redis()
    engine, launched = _engine(monkeypatch, client)
    uid = "already-running"
    client.hset(
        running_nodes_key(uid),
        mapping={
            "node_endpoint": "CursorCloudFactory",
            "unique_id": uid,
            "PID": "4242",
            "status": "running",
        },
    )
    client.hset(heartbeat_key(uid), mapping={"unique_id": uid, "pid": "4242"})
    assert engine.launch("CursorCloudFactory") != uid
    assert launched == ["CursorCloudFactory"]


def test_kill_then_launch_starts_a_replacement(monkeypatch) -> None:
    engine, launched = _engine(monkeypatch, _Redis())
    first = engine.launch("CursorCloudFactory")
    engine.kill("CursorCloudFactory", first)
    second = engine.launch("CursorCloudFactory")
    assert second != first
    assert launched == ["CursorCloudFactory", "CursorCloudFactory"]


def test_kills_in_a_read_are_applied_before_launches() -> None:
    results = [
        (
            LAUNCHREQUEST_STREAM,
            [
                ("1-1", {"node_endpoint": "CursorCloudFactory"}),
                ("1-2", {"node_endpoint": "CursorRemoteFactory"}),
            ],
        ),
        (
            KILLREQUEST_STREAM,
            [("2-1", {"node_endpoint": "CursorCloudFactory", "unique_id": "u"})],
        ),
    ]
    ordered = list(iter_control_messages(results))
    assert [item[0] for item in ordered] == [
        KILLREQUEST_STREAM,
        LAUNCHREQUEST_STREAM,
        LAUNCHREQUEST_STREAM,
    ]
    assert ordered[1][1] == "1-1"
    assert ordered[2][1] == "1-2"


def test_kill_all_asks_the_node_to_stop(monkeypatch) -> None:
    from samdesk_contracts.node_runtime import shutdown_key

    client = _Redis()
    engine, _launched = _engine(monkeypatch, client)
    uid = engine.launch("CursorCloudFactory")
    engine.kill_all()
    assert shutdown_key(uid) in client.ever_set
    assert engine.registry.get(uid) is None


def test_no_launch_after_close(monkeypatch) -> None:
    """A launch the stream thread handles after stop / lock loss ran ``close``
    would start a process no registry stops; it is refused instead."""
    from samdesk_engine.supervisor.executor import NodeLaunchError

    client = _Redis()
    engine, launched = _engine(monkeypatch, client)
    uid = engine.launch("CursorCloudFactory")
    engine.close()
    assert engine.registry.get(uid) is None
    with pytest.raises(NodeLaunchError):
        engine.launch("CursorRemoteFactory")
    assert launched == ["CursorCloudFactory"]
    assert not engine.registry.all_ids()


def test_stream_batch_stops_handling_once_stopped(monkeypatch) -> None:
    """Messages left in a batch after stop stay unacked (pending) and unhandled."""
    from samdesk_engine.supervisor.stream_server import SupervisorServer

    handled: list[str] = []
    acked: list[str] = []

    class _Bus:
        def xreadgroup(self, group, consumer, streams, count=None, block=None):
            _ = group, consumer, count, block
            if streams.get(LAUNCHREQUEST_STREAM) == "0":
                return [
                    (
                        LAUNCHREQUEST_STREAM,
                        [
                            ("5-1", {"node_endpoint": "CursorCloudFactory"}),
                            ("5-2", {"node_endpoint": "CursorRemoteFactory"}),
                        ],
                    )
                ]
            return []

        def xack(self, stream, group, msg_id):
            acked.append(msg_id)

    server = SupervisorServer(_Bus(), engine=None)  # type: ignore[arg-type]

    def handle(stream_name, fields):
        handled.append(fields["node_endpoint"])
        server._stop.set()

    monkeypatch.setattr(server, "_handle_message", handle)
    server._listen_loop()
    assert handled == ["CursorCloudFactory"]
    assert acked == ["5-1"]


def test_pending_control_messages_are_read_before_new_ones() -> None:
    from samdesk_engine.supervisor.stream_server import SupervisorServer

    class _Bus:
        def __init__(self) -> None:
            self.reads: list[dict] = []

        def xreadgroup(self, group, consumer, streams, count=None, block=None):
            _ = group, consumer, count, block
            self.reads.append(dict(streams))
            if streams.get(LAUNCHREQUEST_STREAM) == "0":
                return [
                    (LAUNCHREQUEST_STREAM, [("4-1", {"node_endpoint": "CursorCloudFactory"})])
                ]
            return []

    bus = _Bus()
    server = SupervisorServer(bus, engine=None)
    assert server._next_batch()
    assert bus.reads[0][LAUNCHREQUEST_STREAM] == "0"
    assert len(bus.reads) == 1


def test_a_handler_failure_stays_pending() -> None:
    from samdesk_engine.supervisor.stream_server import SupervisorServer, _MAX_HANDLER_ATTEMPTS

    class _Boom:
        def kill(self, *_args) -> None:
            raise RuntimeError("not ready")

        def launch(self, *_args) -> None:
            raise AssertionError("launch")

    class _Bus:
        def __init__(self) -> None:
            self.acks: list[tuple] = []
            self._n = 0

        def xreadgroup(self, group, consumer, streams, count=None, block=None):
            _ = group, consumer, count, block
            self._n += 1
            if streams.get(KILLREQUEST_STREAM) == "0" and self._n == 1:
                return [
                    (
                        KILLREQUEST_STREAM,
                        [("8-1", {"node_endpoint": "CursorCloudFactory", "unique_id": "u"})],
                    )
                ]
            return []

        def xack(self, stream, group, msg_id) -> None:
            self.acks.append((stream, msg_id))

    bus = _Bus()
    server = SupervisorServer(bus, engine=_Boom())
    entered = {"n": 0}

    def _read():
        entered["n"] += 1
        if entered["n"] > 1:
            server._stop.set()
            return []
        return bus.xreadgroup(
            None, None, {KILLREQUEST_STREAM: "0", LAUNCHREQUEST_STREAM: "0"}
        )

    server._next_batch = _read
    server._stop.wait = lambda *_a, **_k: None
    server._listen_loop()
    assert bus.acks == []
    assert server._handler_attempts[(KILLREQUEST_STREAM, "8-1")] == 1
    assert _MAX_HANDLER_ATTEMPTS >= 1


def test_kill_of_an_untracked_process_asks_it_to_shut_down(monkeypatch) -> None:
    """A hash the start-up sweep missed is not in the registry; the BE must still stop."""
    from samdesk_contracts.node_runtime import shutdown_key

    client = _Redis()
    engine, _ = _engine(monkeypatch, client)
    client.hset(
        running_nodes_key("old"),
        mapping={"node_endpoint": "CursorCloudFactory", "unique_id": "old"},
    )
    assert engine.registry.get("old") is None

    engine.kill("CursorCloudFactory", "old")

    assert client.hashes[shutdown_key("old")] == {"value": "1"}
    assert running_nodes_key("old") not in client.hashes


def test_a_refused_kill_does_not_request_a_shutdown(monkeypatch) -> None:
    from samdesk_contracts.node_runtime import shutdown_key

    client = _Redis()
    engine, _ = _engine(monkeypatch, client)
    client.hset(
        running_nodes_key("old"),
        mapping={"node_endpoint": "CursorCloudFactory", "unique_id": "old"},
    )
    with pytest.raises(NodeKillError):
        engine.kill("CursorRemoteFactory", "old")
    assert shutdown_key("old") not in client.hashes
    assert running_nodes_key("old") in client.hashes


def test_kill_all_stops_only_what_this_generation_launched(monkeypatch) -> None:
    """Another Engine may hold the lock by now; its nodes are not ours to stop."""
    from samdesk_contracts.node_runtime import shutdown_key

    client = _Redis()
    engine, _ = _engine(monkeypatch, client)
    ours = engine.launch("CursorCloudFactory")
    client.hset(
        running_nodes_key("theirs"),
        mapping={"node_endpoint": "CursorCloudFactory", "unique_id": "theirs"},
    )

    engine.kill_all()

    assert shutdown_key(ours) in client.ever_set
    assert running_nodes_key(ours) not in client.hashes
    assert shutdown_key("theirs") not in client.ever_set
    assert running_nodes_key("theirs") in client.hashes


def test_a_launch_records_its_host_and_supervisor(monkeypatch) -> None:
    from samdesk_engine.supervisor.redis_bus import this_host

    client = _Redis()
    engine, _ = _engine(monkeypatch, client)
    engine.owner = "box:1:abc"
    uid = engine.launch("CursorCloudFactory")
    stored = client.hashes[running_nodes_key(uid)]
    assert stored["host"] == this_host()
    assert stored["supervisor"] == "box:1:abc"


def test_an_exited_child_is_not_force_killed_by_pid(monkeypatch) -> None:
    """Windows reuses pids: ``taskkill /F`` on an exited child could hit a stranger."""
    from samdesk_engine.supervisor import process_registry

    calls: list[tuple[int, bool]] = []
    monkeypatch.setattr(
        process_registry, "_taskkill", lambda pid, force: calls.append((pid, force))
    )
    monkeypatch.setattr(process_registry.sys, "platform", "win32")

    exited = _Proc(pid=4242)
    exited.terminate()
    entry = ManagedProcess(
        unique_id="u-exited",
        node_endpoint="CursorCloudFactory",
        parameters="",
        command=[],
        cwd="",
        process=exited,
    )
    process_registry.ProcessRegistry._shutdown_one(entry, grace_seconds=0.0)
    assert calls == []

    stubborn = _Proc(pid=4343)
    entry = ManagedProcess(
        unique_id="u-live",
        node_endpoint="CursorCloudFactory",
        parameters="",
        command=[],
        cwd="",
        process=stubborn,
    )
    process_registry.ProcessRegistry._shutdown_one(entry, grace_seconds=0.0)
    assert calls == [(4343, False), (4343, True)]
