"""The Supervisor runs inside the Engine process and dies with it.

Real Redis (the fenced test port) and real child processes: the Engine starts
the Supervisor on its own threads, shutdown stops every back-end it launched,
start-up clears what a dead Engine left behind, and two Engines on one Redis
never both supervise.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time

import pytest
from samdesk_contracts import BeSpec, SupervisorClient
from samdesk_contracts.node_runtime import (
    heartbeat_key,
    pid_is_alive,
    shutdown_key,
)
from samdesk_contracts.supervisor_client import (
    RUNNINGNODES_PREFIX,
    SUPERVISOR_ALIVE_KEY,
    SUPERVISOR_SINGLETON_KEY,
    running_nodes_key,
)
from samdesk_engine.supervisor import Supervisor, service
from samdesk_engine.supervisor import cleanup
from samdesk_engine.supervisor.redis_bus import this_host

pytestmark = pytest.mark.redis

SLEEPER = [sys.executable, "-c", "import time; time.sleep(120)"]


def _wait(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return bool(predicate())


@pytest.fixture
def sleeper_backend(monkeypatch):
    """One BE type, ``Sleeper``, that runs a real process until it is killed."""
    spec = BeSpec(name="Sleeper", argv=list(SLEEPER))
    monkeypatch.setattr(
        "samdesk_engine.supervisor.executor.discover_backends",
        lambda: {"Sleeper": spec},
    )
    return spec


@pytest.fixture
def spawned():
    """Processes a test starts by hand; killed afterwards whatever happens."""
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


def _supervisor_threads() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.startswith("samdesk-supervisor")]


def test_engine_starts_the_supervisor_in_process(redis_client, sleeper_backend) -> None:
    from samdesk_engine import Engine

    engine = Engine([], start_supervisor=True)
    started = time.monotonic()
    engine.start_services()
    try:
        # Quick: no child process to wait for.
        assert time.monotonic() - started < 5
        supervisor = engine.supervisor
        assert supervisor is not None and supervisor.running
        assert redis_client.get(SUPERVISOR_SINGLETON_KEY) == supervisor.owner
        assert redis_client.get(SUPERVISOR_ALIVE_KEY) == supervisor.owner
        host, pid = supervisor.owner.rsplit(":", 2)[:2]
        assert host == this_host()
        assert int(pid) == __import__("os").getpid()
        assert {"samdesk-supervisor-streams", "samdesk-supervisor-heartbeat"} <= set(
            _supervisor_threads()
        )
        assert SupervisorClient().backend_ok()
    finally:
        engine.shutdown()
    assert redis_client.get(SUPERVISOR_SINGLETON_KEY) is None
    assert redis_client.get(SUPERVISOR_ALIVE_KEY) is None
    assert _wait(lambda: not _supervisor_threads(), 5)


def test_engine_shutdown_kills_its_backends(redis_client, sleeper_backend) -> None:
    from samdesk_engine import Engine

    engine = Engine([], start_supervisor=True)
    engine.start_services()
    try:
        assert engine.supervisor.wait_ready(10)
        client = SupervisorClient()
        client.launch_node("Sleeper", parameters={"MEMBER_ID": "m1"})
        client.launch_node("Sleeper", parameters={"MEMBER_ID": "m2"})

        def hashes():
            return [
                redis_client.hgetall(key)
                for key in redis_client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*")
            ]

        assert _wait(lambda: len(hashes()) == 2)
        pids = [int(h["PID"]) for h in hashes()]
        uids = [h["unique_id"] for h in hashes()]
        assert all(pid_is_alive(pid) for pid in pids)
        assert all(h["host"] == this_host() for h in hashes())
    finally:
        engine.shutdown()
    assert _wait(lambda: not any(pid_is_alive(pid) for pid in pids), 10)
    assert not list(redis_client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*"))
    # The stop confirmed each process gone, so its flag is not left behind.
    for uid in uids:
        assert redis_client.get(shutdown_key(uid)) is None


def test_start_clears_what_a_dead_engine_left(
    redis_client, sleeper_backend, spawned, monkeypatch
) -> None:
    monkeypatch.setattr(cleanup, "ORPHAN_GRACE_SECONDS", 0.3)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait(timeout=10)
    host = this_host()
    # The dead Engine's lock and ALIVE, both still inside their TTL.
    redis_client.set(SUPERVISOR_SINGLETON_KEY, f"{host}:{dead.pid}:deadbeef", ex=10)
    redis_client.set(SUPERVISOR_ALIVE_KEY, f"{host}:{dead.pid}:deadbeef", ex=5)

    # Its BE on this host, still running and ignoring its shutdown flag.
    orphan = spawned()
    redis_client.hset(
        running_nodes_key("stale-here"),
        mapping={
            "node_endpoint": "Sleeper",
            "unique_id": "stale-here",
            "parameters": '{"MEMBER_ID":"m1"}',
            "PID": str(orphan.pid),
            "host": host,
        },
    )
    redis_client.hset(
        heartbeat_key("stale-here"),
        mapping={"unique_id": "stale-here", "pid": str(orphan.pid), "node": "Sleeper"},
    )
    # A record from another host: its pid means nothing here, so it is only
    # flagged and forgotten, never killed by pid.
    bystander = spawned()
    redis_client.hset(
        running_nodes_key("stale-elsewhere"),
        mapping={
            "node_endpoint": "Sleeper",
            "unique_id": "stale-elsewhere",
            "PID": str(bystander.pid),
            "host": "some-other-host",
        },
    )
    redis_client.hset(
        heartbeat_key("stale-elsewhere"),
        mapping={"unique_id": "stale-elsewhere", "pid": str(bystander.pid)},
    )

    supervisor = Supervisor()
    try:
        assert supervisor.start()
        # Taken over at once: the owner pid is dead on this host.
        assert redis_client.get(SUPERVISOR_SINGLETON_KEY) == supervisor.owner
        assert redis_client.get(SUPERVISOR_ALIVE_KEY) == supervisor.owner
        # Keys are swept before start() returns, so the board's launch check
        # at graph load does not see the dead generation as running.
        assert not list(redis_client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*"))
        assert not redis_client.exists(heartbeat_key("stale-here"))
        assert redis_client.get(shutdown_key("stale-here")) == "1"
        assert redis_client.get(shutdown_key("stale-elsewhere")) == "1"
        assert SupervisorClient().list_running() == []

        assert supervisor.wait_ready(10)
        assert _wait(lambda: orphan.poll() is not None, 10)
        assert bystander.poll() is None

        # Nothing is adopted: the graph's launch starts a fresh process.
        SupervisorClient().launch_node("Sleeper", parameters={"MEMBER_ID": "m1"})
        assert _wait(
            lambda: len(list(redis_client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*"))) == 1
        )
        (key,) = list(redis_client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*"))
        assert redis_client.hget(key, "unique_id") != "stale-here"
    finally:
        supervisor.stop()


def test_a_second_engine_on_the_same_redis_stands_by(redis_client, sleeper_backend) -> None:
    first = Supervisor()
    second = Supervisor()
    try:
        assert first.start()
        assert not second.start()
        assert second.state == service.STANDBY
        assert second.holder == first.owner
        # Standing by touches nothing the holder owns.
        second.stop()
        assert redis_client.get(SUPERVISOR_SINGLETON_KEY) == first.owner
        assert redis_client.get(SUPERVISOR_ALIVE_KEY) == first.owner

        first.stop()
        assert redis_client.get(SUPERVISOR_SINGLETON_KEY) is None
        # The panel's start button retries; now the lock is free.
        assert second.start()
        assert redis_client.get(SUPERVISOR_SINGLETON_KEY) == second.owner
    finally:
        first.stop()
        second.stop()


def test_two_engines_one_redis_only_one_supervises(redis_client, sleeper_backend) -> None:
    """The Engine keeps running its UI on standby; only the holder consumes."""
    from samdesk_engine import Engine

    one = Engine([], start_supervisor=True)
    two = Engine([], start_supervisor=True)
    one.start_services()
    two.start_services()
    try:
        assert one.supervisor.running
        assert two.supervisor.state == service.STANDBY
        assert not two.ensure_supervisor()
    finally:
        two.shutdown()
        assert redis_client.get(SUPERVISOR_SINGLETON_KEY) == one.supervisor.owner
        one.shutdown()


def test_a_live_lock_from_another_host_is_not_stolen(redis_client, sleeper_backend) -> None:
    redis_client.set(SUPERVISOR_SINGLETON_KEY, "some-other-host:1:cafe", ex=10)
    supervisor = Supervisor()
    try:
        assert not supervisor.start()
        assert supervisor.state == service.STANDBY
        assert redis_client.get(SUPERVISOR_SINGLETON_KEY) == "some-other-host:1:cafe"
    finally:
        supervisor.stop()


def test_losing_the_lock_stops_this_supervisors_backends(
    redis_client, sleeper_backend
) -> None:
    supervisor = Supervisor()
    try:
        assert supervisor.start()
        assert supervisor.wait_ready(10)
        SupervisorClient().launch_node("Sleeper", parameters={"MEMBER_ID": "m1"})
        assert _wait(
            lambda: len(list(redis_client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*"))) == 1
        )
        (key,) = list(redis_client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*"))
        pid = int(redis_client.hget(key, "PID"))

        redis_client.set(SUPERVISOR_SINGLETON_KEY, "some-other-host:1:cafe", ex=10)
        assert _wait(lambda: supervisor.state == service.LOST, 8)
        assert _wait(lambda: not pid_is_alive(pid), 10)
        supervisor.stop()
        # The new holder's lock is left alone.
        assert redis_client.get(SUPERVISOR_SINGLETON_KEY) == "some-other-host:1:cafe"
    finally:
        supervisor.stop()
