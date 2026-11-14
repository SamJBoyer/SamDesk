"""``NODE:SHUTDOWN`` flags expire, and are dropped once the node is gone.

Real Redis on the fenced test port (docs/bugs/supervisor_singleton_and_shutdown_robustness.md,
item 3). A flag must still outlive the node's next few checks, so a running
back-end sees it in time.
"""

from __future__ import annotations

import sys
import time
import uuid

import pytest
from samdesk_contracts import BeSpec, SupervisorClient
from samdesk_contracts.node_runtime import (
    HEARTBEAT_INTERVAL_SEC,
    NODE_SHUTDOWN_KEY,
    SHUTDOWN_FLAG_TTL_SEC,
    NodeRuntime,
    heartbeat_key,
    pid_is_alive,
    request_shutdown,
    shutdown_key,
)
from samdesk_contracts.supervisor_client import RUNNINGNODES_PREFIX, running_nodes_key
from samdesk_engine.supervisor import Supervisor, cleanup
from samdesk_engine.supervisor.executor import ExecutionEngine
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


def _ttl_ok(client, key: str) -> bool:
    return 0 < client.ttl(key) <= SHUTDOWN_FLAG_TTL_SEC


@pytest.fixture
def sleeper_backend(monkeypatch):
    spec = BeSpec(name="Sleeper", argv=list(SLEEPER))
    monkeypatch.setattr(
        "samdesk_engine.supervisor.executor.discover_backends",
        lambda: {"Sleeper": spec},
    )
    return spec


def test_the_ttl_outlives_several_node_checks() -> None:
    # A node checks once per heartbeat; a swept orphan gets ORPHAN_GRACE_SECONDS.
    assert SHUTDOWN_FLAG_TTL_SEC >= 6 * HEARTBEAT_INTERVAL_SEC
    assert SHUTDOWN_FLAG_TTL_SEC > 2 * cleanup.ORPHAN_GRACE_SECONDS


def test_request_shutdown_sets_an_expiring_flag(redis_client) -> None:
    uid = f"test-{uuid.uuid4()}"
    try:
        request_shutdown(redis_client, uid)
        assert redis_client.get(shutdown_key(uid)) == "1"
        assert _ttl_ok(redis_client, shutdown_key(uid))

        request_shutdown(redis_client)
        assert redis_client.get(NODE_SHUTDOWN_KEY) == "1"
        assert _ttl_ok(redis_client, NODE_SHUTDOWN_KEY)

        request_shutdown(redis_client, uid, ttl=2)
        assert 0 < redis_client.ttl(shutdown_key(uid)) <= 2
        assert _wait(lambda: redis_client.get(shutdown_key(uid)) is None, 5)
    finally:
        redis_client.delete(shutdown_key(uid), NODE_SHUTDOWN_KEY)


def test_a_runtime_sees_the_flag_and_drops_it_when_it_stops(redis_client) -> None:
    uid = f"test-{uuid.uuid4()}"
    runtime = NodeRuntime("probe", unique_id=uid, interval=0.1, force_exit=False)
    runtime.start()
    try:
        request_shutdown(redis_client, uid)
        assert _wait(runtime.should_stop, 3)
    finally:
        runtime.stop()
    assert redis_client.get(shutdown_key(uid)) is None
    assert not redis_client.exists(heartbeat_key(uid))


def test_the_start_up_sweep_flags_with_a_ttl(redis_client, sleeper_backend) -> None:
    redis_client.hset(
        running_nodes_key("stale-elsewhere"),
        mapping={
            "node_endpoint": "Sleeper",
            "unique_id": "stale-elsewhere",
            "PID": "4242",
            "host": "some-other-host",
        },
    )
    supervisor = Supervisor()
    try:
        assert supervisor.start()
        # Another host's node: only the flag can stop it, so it stays until the TTL.
        assert redis_client.get(shutdown_key("stale-elsewhere")) == "1"
        assert _ttl_ok(redis_client, shutdown_key("stale-elsewhere"))
    finally:
        supervisor.stop()
        redis_client.delete(shutdown_key("stale-elsewhere"))


def test_a_killed_backend_leaves_no_flag(redis_client, sleeper_backend) -> None:
    supervisor = Supervisor()
    try:
        assert supervisor.start()
        assert supervisor.wait_ready(10)
        client = SupervisorClient()
        client.launch_node("Sleeper", parameters={"MEMBER_ID": "m1"})

        def keys():
            return list(redis_client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*"))

        assert _wait(lambda: len(keys()) == 1)
        (key,) = keys()
        uid = redis_client.hget(key, "unique_id")
        pid = int(redis_client.hget(key, "PID"))
        assert redis_client.hget(key, "host") == this_host()

        client.kill_node("Sleeper", uid)
        assert _wait(lambda: not pid_is_alive(pid), 10)
        assert _wait(lambda: not keys(), 10)
        assert redis_client.get(shutdown_key(uid)) is None
    finally:
        supervisor.stop()


def test_kill_of_an_untracked_hash_flags_with_a_ttl(redis_client, sleeper_backend) -> None:
    engine = ExecutionEngine(redis_client)
    redis_client.hset(
        running_nodes_key("old"),
        mapping={"node_endpoint": "Sleeper", "unique_id": "old"},
    )
    try:
        engine.kill("Sleeper", "old")
        assert redis_client.get(shutdown_key("old")) == "1"
        assert _ttl_ok(redis_client, shutdown_key("old"))
        assert not redis_client.exists(running_nodes_key("old"))
    finally:
        redis_client.delete(shutdown_key("old"), running_nodes_key("old"))


def test_stop_drops_the_flags_of_the_backends_it_stopped(redis_client, sleeper_backend) -> None:
    supervisor = Supervisor()
    try:
        assert supervisor.start()
        assert supervisor.wait_ready(10)
        SupervisorClient().launch_node("Sleeper", parameters={"MEMBER_ID": "m1"})
        assert _wait(
            lambda: len(list(redis_client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*"))) == 1
        )
        (key,) = list(redis_client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*"))
        uid = redis_client.hget(key, "unique_id")
        pid = int(redis_client.hget(key, "PID"))
    finally:
        supervisor.stop()
    assert _wait(lambda: not pid_is_alive(pid), 10)
    assert redis_client.get(shutdown_key(uid)) is None
    assert not list(redis_client.scan_iter(match="NODE:SHUTDOWN*"))
