"""Agent traces and logs through the trace DB, filed by the Engine's trace sync."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from samdesk_contracts import TRACE_DB, flush_live_redis
from samdesk_contracts.trace import (
    LOG_STREAM,
    TRACE_STREAM,
    TraceFile,
    log_path,
    trace_meta_key,
    trace_path,
    trace_redis_url,
)
from samdesk_engine.trace_sync import TraceSync


def _records(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_trace_db_is_db_one_of_the_bus_server() -> None:
    assert trace_redis_url("redis://127.0.0.1:6390/0") == "redis://127.0.0.1:6390/1"


def test_flush_refuses_the_trace_db() -> None:
    with pytest.raises(ValueError):
        flush_live_redis(f"redis://127.0.0.1:6390/{TRACE_DB}")


def test_redis_down_falls_back_to_the_file(redis_down) -> None:
    trace = TraceFile.open("bc-down1", graph="g", issue="1")
    trace.write("run", run_id="run-1")
    trace.log("assistant hello")
    assert [r["kind"] for r in _records(trace.path)] == ["run"]
    assert not log_path(trace.path).exists()


@pytest.fixture
def trace_db(redis_client):
    """The trace DB on the opted-in server, flushed around the test."""
    import redis as redis_lib

    client = redis_lib.Redis.from_url(trace_redis_url(), decode_responses=True)
    client.flushdb()
    try:
        yield client
    finally:
        client.flushdb()
        client.close()


@pytest.mark.redis
def test_writers_publish_and_trace_sync_files_them(trace_db, redis_client) -> None:
    trace = TraceFile.open("bc-redis1", graph="mega_cloud.json", issue="#261")
    trace.write("run", run_id="run-1", prompt="Fix it")
    trace.write("assistant", text="done")
    trace.log("tool Shell completed")

    assert trace.path == trace_path(agent_id="bc-redis1", graph="mega_cloud", issue="261")
    assert not trace.path.exists()
    assert trace_db.xlen(TRACE_STREAM) == 2
    assert trace_db.xlen(LOG_STREAM) == 1
    assert trace_db.hgetall(trace_meta_key("bc-redis1"))["graph"] == "mega_cloud.json"
    assert trace_db.ttl(trace_meta_key("bc-redis1")) > 0
    assert redis_client.xlen(TRACE_STREAM) == 0

    sync = TraceSync()
    assert sync.sync_once() == 3
    assert [r["kind"] for r in _records(trace.path)] == ["run", "assistant"]
    (line,) = log_path(trace.path).read_text(encoding="utf-8").splitlines()
    assert line.endswith("[INFO] ?: tool Shell completed")
    assert sync.sync_once() == 0

    reattached = TraceFile.open("bc-redis1")
    assert (reattached.graph, reattached.issue) == ("mega_cloud.json", "#261")
    assert reattached.path == trace.path
    reattached.write("reattach", run_id="run-1")
    restarted = TraceSync()
    assert restarted.sync_once() == 1
    assert [r["kind"] for r in _records(trace.path)] == ["run", "assistant", "reattach"]


@pytest.mark.redis
def test_flushing_the_bus_keeps_traces(trace_db, redis_client) -> None:
    TraceFile.open("bc-keep1", graph="g", issue="2").write("run", run_id="r")
    flush_live_redis()
    assert trace_db.xlen(TRACE_STREAM) == 1


def test_engine_services_run_trace_sync(monkeypatch) -> None:
    from samdesk_engine import services
    from samdesk_engine.engine import Engine

    monkeypatch.setattr(services, "start_supervisor", lambda: True)
    engine = Engine([], start_supervisor=True)
    engine.start_services()
    try:
        assert engine.trace_sync is not None and engine.trace_sync.running
    finally:
        engine.shutdown()
    assert not engine.trace_sync.running
