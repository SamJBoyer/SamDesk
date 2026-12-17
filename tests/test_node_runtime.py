"""NodeRuntime heartbeat, kill switch, and Supervisor stale-hash cleanup."""

from __future__ import annotations

import os
import time
import uuid

import pytest

from samdesk_contracts.node_runtime import (
    HEARTBEAT_GRACE_SEC,
    HEARTBEAT_TTL_SEC,
    NodeRuntime,
    heartbeat_key,
    is_reported_node_alive,
    pid_is_alive,
    request_shutdown,
    shutdown_key,
)
from samdesk_contracts.supervisor_client import SupervisorClient

pytestmark = [pytest.mark.redis]


def test_pid_is_alive_reports_this_process() -> None:
    assert pid_is_alive(os.getpid())
    assert not pid_is_alive(0)
    assert not pid_is_alive(2_000_000_000)


def test_heartbeat_writes_this_pid(redis_client) -> None:
    uid = f"test-{uuid.uuid4()}"
    runtime = NodeRuntime("probe", unique_id=uid, interval=0.2, force_exit=False)
    runtime.start()
    try:
        key = heartbeat_key(uid)
        deadline = time.time() + 2
        data = {}
        while time.time() < deadline:
            data = redis_client.hgetall(key)
            if data.get("pid") == str(os.getpid()):
                break
            time.sleep(0.05)
        assert data.get("pid") == str(os.getpid())
        assert data.get("status") == "running"
        assert data.get("node") == "probe"
    finally:
        runtime.stop()
        redis_client.delete(heartbeat_key(uid))


def test_shutdown_flag_stops_the_runtime(redis_client) -> None:
    uid = f"test-{uuid.uuid4()}"
    runtime = NodeRuntime("probe", unique_id=uid, interval=0.1, force_exit=False)
    runtime.start()
    try:
        assert not runtime.should_stop()
        request_shutdown(redis_client, uid)
        deadline = time.time() + 2
        while time.time() < deadline and not runtime.should_stop():
            time.sleep(0.05)
        assert runtime.should_stop()
    finally:
        runtime.stop()
        redis_client.delete(shutdown_key(uid), heartbeat_key(uid))


def test_stale_runningnodes_hash_is_not_alive(redis_client) -> None:
    uid = f"test-{uuid.uuid4()}"
    entry = {
        "unique_id": uid,
        "node_endpoint": "probe",
        "PID": "199999999",
        "status": "running",
        "launched_at": "2020-01-01T00:00:00+00:00",
    }
    assert not is_reported_node_alive(entry, redis_client)


def test_heartbeat_hash_is_alive_even_if_pid_is_bogus(redis_client) -> None:
    uid = f"test-{uuid.uuid4()}"
    redis_client.hset(
        heartbeat_key(uid),
        mapping={
            "pid": "199999999",
            "status": "running",
            "node": "probe",
            "unique_id": uid,
            "ts": "2020-01-01T00:00:00+00:00",
        },
    )
    redis_client.expire(heartbeat_key(uid), HEARTBEAT_TTL_SEC)
    entry = {
        "unique_id": uid,
        "node_endpoint": "probe",
        "PID": "199999999",
        "status": "running",
        "launched_at": "2020-01-01T00:00:00+00:00",
    }
    assert not pid_is_alive(199999999)
    try:
        assert is_reported_node_alive(entry, redis_client)
    finally:
        redis_client.delete(heartbeat_key(uid))


def test_list_running_includes_heartbeat_without_runningnodes(redis_client) -> None:
    uid = f"test-{uuid.uuid4()}"
    redis_client.hset(
        heartbeat_key(uid),
        mapping={
            "pid": "12345",
            "status": "running",
            "node": "CursorCloudFactory",
            "unique_id": uid,
            "ts": "2020-01-01T00:00:00+00:00",
        },
    )
    redis_client.expire(heartbeat_key(uid), HEARTBEAT_TTL_SEC)
    try:
        running = SupervisorClient().list_running()
        match = [e for e in running if e.get("unique_id") == uid]
        assert match
        assert match[0].get("node_endpoint") == "CursorCloudFactory"
        assert match[0].get("node_pid") == "12345"
    finally:
        redis_client.delete(heartbeat_key(uid))


def test_fresh_launch_is_trusted_on_live_popen_pid(redis_client) -> None:
    from datetime import datetime, timezone

    uid = f"test-{uuid.uuid4()}"
    entry = {
        "unique_id": uid,
        "node_endpoint": "probe",
        "PID": str(os.getpid()),
        "status": "running",
        "launched_at": datetime.now(timezone.utc).isoformat(),
    }
    assert is_reported_node_alive(entry, redis_client)
    _ = HEARTBEAT_GRACE_SEC
