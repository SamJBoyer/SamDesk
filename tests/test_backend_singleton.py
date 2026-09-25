"""Supervisor keeps one process per backend type."""

from __future__ import annotations

import fnmatch

from megadesk_contracts import BeSpec
from megadesk_contracts.node_runtime import heartbeat_key
from megadesk_contracts.supervisor_client import (
    KILLREQUEST_STREAM,
    LAUNCHREQUEST_STREAM,
    running_nodes_key,
)
from supervisor.engine import ExecutionEngine
from supervisor.process_registry import ManagedProcess
from supervisor.stream_server import iter_control_messages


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

    def hset(self, key: str, mapping: dict | None = None, **_kwargs: object) -> None:
        self.hashes[key] = {str(k): str(v) for k, v in (mapping or {}).items()}

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    def exists(self, key: str) -> int:
        return 1 if key in self.hashes else 0

    def delete(self, key: str) -> None:
        self.hashes.pop(key, None)

    def set(self, key: str, value: str, **_kwargs: object) -> None:
        self.hashes[key] = {"value": value}

    def scan_iter(self, match: str = "*", count: int = 100):
        for key in list(self.hashes):
            if fnmatch.fnmatch(key, match):
                yield key


def _engine(monkeypatch, client: _Redis) -> tuple[ExecutionEngine, list[str]]:
    monkeypatch.setattr("supervisor.engine.discover_backends", lambda: {})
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

    monkeypatch.setattr("supervisor.engine.launch_spec", fake_launch)
    engine = ExecutionEngine(client)
    engine._backends["cloud_factory"] = BeSpec(
        name="cloud_factory", argv=["python", "-c", "pass"]
    )
    engine._backends["cloud_remote"] = BeSpec(
        name="cloud_remote", argv=["python", "-c", "pass"]
    )
    return engine, launched


def test_second_launch_of_the_same_backend_keeps_the_first(monkeypatch) -> None:
    engine, launched = _engine(monkeypatch, _Redis())
    first = engine.launch("cloud_factory", parameters='{"MEMBER_ID":"a"}')
    second = engine.launch("cloud_factory", parameters='{"MEMBER_ID":"b"}')
    assert second == first
    assert launched == ["cloud_factory"]


def test_a_different_backend_type_still_starts(monkeypatch) -> None:
    engine, launched = _engine(monkeypatch, _Redis())
    factory = engine.launch("cloud_factory")
    remote = engine.launch("cloud_remote")
    assert factory != remote
    assert launched == ["cloud_factory", "cloud_remote"]


def test_a_dead_process_does_not_block_the_next_launch(monkeypatch) -> None:
    client = _Redis()
    engine, launched = _engine(monkeypatch, client)
    first = engine.launch("cloud_factory")
    entry = engine.registry.get(first)
    assert entry is not None
    entry.process.terminate()
    # Heartbeat can outlive the process. A dead registry entry must not count.
    client.hset(heartbeat_key(first), mapping={"unique_id": first, "pid": "1"})
    second = engine.launch("cloud_factory")
    assert second != first
    assert launched == ["cloud_factory", "cloud_factory"]


def test_heartbeat_after_restart_blocks_a_second_process(monkeypatch) -> None:
    client = _Redis()
    engine, launched = _engine(monkeypatch, client)
    uid = "already-running"
    client.hset(
        running_nodes_key(uid),
        mapping={
            "node_endpoint": "cloud_factory",
            "unique_id": uid,
            "PID": "4242",
            "status": "running",
        },
    )
    client.hset(heartbeat_key(uid), mapping={"unique_id": uid, "pid": "4242"})
    assert engine.launch("cloud_factory") == uid
    assert launched == []


def test_kill_then_launch_starts_a_replacement(monkeypatch) -> None:
    engine, launched = _engine(monkeypatch, _Redis())
    first = engine.launch("cloud_factory")
    engine.kill("cloud_factory", first)
    second = engine.launch("cloud_factory")
    assert second != first
    assert launched == ["cloud_factory", "cloud_factory"]


def test_kills_in_a_read_are_applied_before_launches() -> None:
    results = [
        (
            LAUNCHREQUEST_STREAM,
            [
                ("1-1", {"node_endpoint": "cloud_factory"}),
                ("1-2", {"node_endpoint": "cloud_remote"}),
            ],
        ),
        (
            KILLREQUEST_STREAM,
            [("2-1", {"node_endpoint": "cloud_factory", "unique_id": "u"})],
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
