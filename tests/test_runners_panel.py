"""Running-graphs panel (#505): lifecycle requests, the viewed graph, and the
"Redis down" / "runner not responding" states.

Headless half: ``samdesk_contracts.runner.requester.send_request`` and
``samdesk_canvas.panels.runners.read_runners`` against real Redis (the fenced
test port) and a real Supervisor whose runners are ``tests/runner_stub.py``.
Canvas half: the "graphs" tab of the Supervisor panel, driven through its
buttons in a booted canvas.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest
from samdesk_contracts.pubsub import TONE_OK, TONE_WARN
from samdesk_contracts.runner import protocol as rp
from samdesk_contracts.runner.requester import send_request

from samdesk_canvas.panels import runners as runners_mod
from samdesk_canvas.panels.runners import (
    NOT_RESPONDING,
    describe_reply,
    read_runners,
)

STUB = Path(__file__).with_name("runner_stub.py")
CLOSED = "redis://127.0.0.1:1/0"


def stub_command(graph: str) -> list[str]:
    return [sys.executable, str(STUB), "--graph", graph]


def _wait(predicate, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return bool(predicate())


def write_graph(graphs: Path, name: str) -> Path:
    path = graphs / f"{name}.json"
    path.write_text(json.dumps({"members": {}, "connections": []}), encoding="utf-8")
    return path


@pytest.fixture
def graphs(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "graphs"
    path.mkdir()
    monkeypatch.setenv("SAMDESK_GRAPHS_ROOT", str(path))
    return path


@pytest.fixture
def supervisor(redis_client, graphs):
    from samdesk_engine.supervisor import Supervisor
    from samdesk_engine.supervisor.runners import RestartPolicy

    sup = Supervisor(
        graphs_dir=graphs,
        running_file=graphs / "RUNNING",
        runner_command=stub_command,
        runner_stop_grace=5.0,
        runner_heartbeat_grace=10.0,
        runner_monitor_interval=0.1,
        restart_policy=RestartPolicy(backoff_base=0.1, backoff_max=0.5, max_restarts=3, stable_seconds=60),
    )
    assert sup.start()
    assert sup.wait_ready(20)
    try:
        yield sup
    finally:
        sup.stop()


def seed_runner(client, graph: str, *, beat: bool = True, member_error: str = "") -> None:
    """The keys a live runner writes: heartbeat, graph snapshot, a member, events."""
    if beat:
        client.hset(
            rp.heartbeat_key(graph),
            mapping=rp.Heartbeat(graph, "a" * 32, 4242, "here", rp.GRAPH_RUNNING, "2026-01-01T00:00:00+00:00").fields(),
        )
        client.expire(rp.heartbeat_key(graph), rp.RUNNER_HEARTBEAT_TTL_SEC)
    document = {
        "members": {"m1": {"member_id": "m1", "node_name": "Pulse", "position": [0, 0]}},
        "connections": [],
    }
    client.hset(
        rp.state_key(graph),
        mapping=rp.GraphSnapshot(graph, "a" * 32, rp.GRAPH_RUNNING, 0, document).fields(),
    )
    member = rp.MemberSnapshot(
        graph,
        "m1",
        "Pulse",
        rp.MEMBER_ERROR if member_error else rp.MEMBER_OK,
        backends={"PulseBe": "u" * 32},
        error=member_error,
    )
    client.hset(rp.member_key(graph, "m1"), mapping=member.fields())
    client.hset("NODEHB:" + "u" * 32, mapping={"pid": "1"})
    stream = rp.events_stream(graph)
    client.xadd(stream, rp.status_event(graph, rp.GRAPH_RUNNING))
    client.xadd(stream, rp.member_event(member))
    client.xadd(stream, rp.when_event(graph, "m1", "WHEN"))
    client.sadd(rp.GRAPHS_KEY, graph)


# --- headless: requester and reader -------------------------------------------------


def test_start_and_stop_through_the_supervisor(redis_client, graphs, supervisor) -> None:
    write_graph(graphs, "alpha")
    started = send_request(redis_client, rp.lifecycle_start("alpha", sender="canvas"))
    assert started.ok and started.result["started"] is True, started
    assert describe_reply("start", "alpha", started)[1] == TONE_OK
    assert not redis_client.exists(rp.reply_key(started.id))  # the requester deletes it

    def running() -> bool:
        row = read_runners(redis_client).row("alpha")
        return row is not None and row.state == rp.GRAPH_RUNNING

    assert _wait(running)
    row = read_runners(redis_client).row("alpha")
    assert row.beat_age is not None and 0 <= row.beat_age <= rp.RUNNER_HEARTBEAT_TTL_SEC
    assert row.runner_id == started.result["runner_id"]

    again = send_request(redis_client, rp.lifecycle_start("alpha"))
    assert describe_reply("start", "alpha", again) == ("alpha already runs", "note")

    stopped = send_request(redis_client, rp.lifecycle_stop("alpha"))
    assert stopped.ok and stopped.result["stopped"] is True, stopped
    assert describe_reply("stop", "alpha", stopped) == ("stopped alpha", TONE_OK)
    snap = read_runners(redis_client)
    assert snap.redis_ok and snap.row("alpha") is None


def test_no_reply_is_a_timeout_with_an_unknown_outcome(redis_client) -> None:
    # Nobody serves RUNNER:LIFECYCLE.
    request = rp.lifecycle_start("alpha", timeout_ms=300)
    t0 = time.monotonic()
    reply = send_request(redis_client, request, poll_ms=100)
    assert time.monotonic() - t0 < 3
    assert not reply.ok and reply.error == rp.E_TIMEOUT
    text, tone = describe_reply("start", "alpha", reply)
    assert "outcome is unknown" in text and tone == TONE_WARN
    assert redis_client.xlen(rp.LIFECYCLE_STREAM) == 1  # it was sent


def test_redis_down_is_a_reply_not_an_exception() -> None:
    import redis

    client = redis.Redis.from_url(CLOSED, decode_responses=True, socket_connect_timeout=0.5)
    reply = send_request(client, rp.lifecycle_stop("alpha"))
    assert not reply.ok and reply.error == rp.E_REDIS_DOWN
    assert "not sent" in reply.detail
    snap = read_runners(client)
    assert not snap.redis_ok and snap.rows == () and snap.error


def test_read_runners_reports_live_not_responding_and_failed(redis_client) -> None:
    seed_runner(redis_client, "alpha", member_error="")
    redis_client.sadd(rp.GRAPHS_KEY, "ghost")  # in the running set, no heartbeat
    redis_client.sadd(rp.GRAPHS_KEY, "dead")
    redis_client.xadd(rp.events_stream("dead"), rp.status_event("dead", rp.GRAPH_FAILED, "gave up after 5 restarts"))

    snap = read_runners(redis_client)
    assert snap.redis_ok
    assert [r.graph for r in snap.rows] == ["alpha", "dead", "ghost"]

    alpha = snap.row("alpha")
    assert alpha.state == rp.GRAPH_RUNNING and alpha.responding and alpha.pid == 4242
    assert alpha.beat_age is not None
    (member,) = alpha.members
    assert (member.node_name, member.status) == ("Pulse", rp.MEMBER_OK)
    (backend,) = member.backends
    assert (backend.endpoint, backend.alive) == ("PulseBe", True)
    # Newest first; an ``ok`` member publish is not a line.
    assert "when m1 WHEN" in alpha.activity[0] and "running" in alpha.activity[1]
    assert len(alpha.activity) == 2

    ghost = snap.row("ghost")
    assert ghost.state == NOT_RESPONDING and not ghost.responding and ghost.beat_age is None
    assert "no heartbeat" in runners_mod.detail_text(ghost)
    assert NOT_RESPONDING in runners_mod.row_label(ghost, viewed="")

    dead = snap.row("dead")
    assert dead.state == rp.GRAPH_FAILED and "gave up" in dead.detail


def test_member_errors_show_in_activity(redis_client) -> None:
    seed_runner(redis_client, "alpha", member_error="hook raised")
    alpha = read_runners(redis_client).row("alpha")
    assert any("error · hook raised" in line for line in alpha.activity)
    assert "hook raised" in runners_mod.detail_text(alpha)


def test_describe_reply_errors() -> None:
    rid = rp.new_request_id()
    refused = rp.reply_error(rid, rp.E_UNKNOWN_GRAPH, "no graph nope.json")
    assert describe_reply("start", "nope", refused) == (
        "start nope refused: unknown_graph · no graph nope.json",
        TONE_WARN,
    )
    assert describe_reply("reload", "a", rp.reply_ok(rid, {})) == ("reloaded a", TONE_OK)
    assert describe_reply("stop", "a", rp.reply_ok(rid, {"stopped": False}))[0] == "a was not running"


# --- canvas: the graphs tab ------------------------------------------------------------

PREFIX = "supervisor_panel_window::graphs"


def tag(suffix: str) -> str:
    return f"{PREFIX}::{suffix}"


# Ask for ``redis_client`` before ``tab``: the tab's client is made on the
# first frame, with whatever ``REDIS_URL`` is then (the fence until
# ``redis_client`` opts in).
@pytest.fixture
def tab(tmp_path, graphs, artifacts_dir, fast_polling, monkeypatch):
    """A booted canvas with the Supervisor panel, viewing ``graphs/alpha.json``."""
    from samdesk_ui import frame_pump
    from samdesk_canvas.testing import CanvasHarness

    monkeypatch.setattr(runners_mod, "POLL_S", 0.05)
    write_graph(graphs, "alpha")
    write_graph(graphs, "beta")
    frame_pump.reset()
    canvas = CanvasHarness(
        graph_path=graphs / "alpha.json",
        artifacts_dir=artifacts_dir,
        supervisor_panel=True,
    )
    canvas.boot()
    try:
        yield canvas
    finally:
        canvas.shutdown()
        frame_pump.reset()


def view(harness):
    return harness.engine.panel("supervisor").runners


def click(tag_name: str) -> None:
    import dearpygui.dearpygui as dpg
    from samdesk_canvas.testing import invoke_callback

    callback = dpg.get_item_callback(tag_name)
    assert callback is not None, f"{tag_name} has no callback"
    invoke_callback(callback, tag_name, None, None)


def text(tag_name: str) -> str:
    import dearpygui.dearpygui as dpg

    return str(dpg.get_value(tag_name) or "")


def items(tag_name: str) -> list[str]:
    import dearpygui.dearpygui as dpg

    return list(dpg.get_item_configuration(tag_name).get("items") or [])


@pytest.mark.canvas
def test_tab_starts_and_stops_a_graph(redis_client, supervisor, tab) -> None:
    import dearpygui.dearpygui as dpg

    runners = view(tab)
    assert dpg.does_item_exist("supervisor_panel_window::tab_graphs")
    tab.wait_until(lambda: runners.read_once and runners.snapshot.redis_ok, timeout=10)
    assert runners.viewed == "alpha"
    assert text(tag("viewed")) == "viewing alpha"
    assert "alpha" in items(tag("graph")) and text(tag("graph")) == "alpha"

    t0 = time.monotonic()
    click(tag("start"))
    assert time.monotonic() - t0 < 0.5  # the request runs on a worker
    assert runners.in_flight == {"alpha": "start"}
    # A second press while the first waits is refused, not queued.
    assert runners.request("start", "alpha") is False

    def shown(state: str) -> bool:
        row = runners.snapshot.row("alpha")
        return row is not None and row.state == state

    tab.wait_until(lambda: shown(rp.GRAPH_RUNNING) and not runners.in_flight, timeout=20)
    assert runners.last_reply.startswith("started alpha")
    tab.pump(2)
    (label,) = items(tag("running"))
    assert label.startswith("> alpha · running · beat")
    detail = text(tag("detail"))
    assert detail.startswith("alpha  running") and "members: none published" in detail
    assert redis_client.smembers(rp.GRAPHS_KEY) == {"alpha"}

    click(tag("stop"))
    assert runners.in_flight == {"alpha": "stop"}
    tab.wait_until(lambda: not runners.in_flight and runners.snapshot.row("alpha") is None, timeout=20)
    assert runners.last_reply == "stopped alpha"
    tab.pump(2)
    assert items(tag("running")) == ["(none running)"]
    assert not redis_client.exists(rp.GRAPHS_KEY)


@pytest.mark.canvas
def test_view_selection_switches_the_viewed_runner_and_sends_nothing(
    runner_canvas, runner_stack, monkeypatch
) -> None:
    """The tab's view on the viewer board (#504): real runners, nothing sent."""
    import dearpygui.dearpygui as dpg

    monkeypatch.setattr(runners_mod, "POLL_S", 0.05)
    pulse = {"type": "samdesk", "node_name": "Pulse", "position": [40, 40], "parameters": {"TIMER_ON": "0"}}
    runner_stack.start("beta", {"members": {"b1": {**pulse, "member_id": "b1"}}, "connections": []})
    tab = runner_canvas("alpha", {"members": {"a1": {**pulse, "member_id": "a1"}}, "connections": []}, supervisor_panel=True)
    client = runner_stack.client
    lifecycle = client.xlen(rp.LIFECYCLE_STREAM)
    runners = view(tab)
    tab.wait_until(lambda: runners.snapshot.row("beta") is not None and runners.viewed == "alpha", timeout=10)
    tab.pump(2)
    labels = items(tag("running"))
    assert labels[0].startswith("> alpha") and labels[1].startswith("  beta")

    # Choose beta in the list, then view it.
    invoke = dpg.get_item_callback(tag("running"))
    invoke(tag("running"), labels[1], None)
    assert runners.selected == "beta"
    click(tag("view"))
    tab.wait_until(
        lambda: tab.board.viewed_graph() == "beta" and tab.board.viewer.link.document is not None,
        timeout=10,
    )
    tab.pump(3)  # deliver CANVAS:GRAPH to the tab
    assert set(tab.model.members) == {"b1"}, "the board shows beta's runner"
    assert runners.viewed == "beta"
    assert text(tag("viewed")) == "viewing beta"
    tab.wait_until(lambda: items(tag("running"))[1].startswith("> beta"), timeout=5)
    # Viewing is not a lifecycle command: nothing was sent, nothing stopped.
    assert client.xlen(rp.LIFECYCLE_STREAM) == lifecycle
    assert client.smembers(rp.GRAPHS_KEY) == {"alpha", "beta"}
    assert client.exists(rp.heartbeat_key("alpha"))
    # The viewed graph is remembered for the next boot (graphs/CURRENT).
    from samdesk_canvas.board.graph_model import read_last_graph_path

    assert Path(read_last_graph_path()).stem == "beta"


@pytest.mark.canvas
def test_runner_not_responding_is_shown(redis_client, tab) -> None:
    import dearpygui.dearpygui as dpg
    from samdesk_contracts.chrome import STATUS_WARN

    runners = view(tab)
    redis_client.sadd(rp.GRAPHS_KEY, "alpha")
    tab.wait_until(lambda: runners.snapshot.row("alpha") is not None, timeout=10)
    tab.pump(2)
    assert items(tag("running")) == ["> alpha · not responding"]
    assert "1 not responding" in text(tag("summary"))
    assert "no heartbeat" in text(tag("detail"))
    color = dpg.get_item_configuration(tag("detail")).get("color")
    assert tuple(round(c * 255) if c <= 1 else round(c) for c in color[:3]) == STATUS_WARN[:3]


@pytest.mark.canvas
def test_redis_down_is_shown_and_requests_report_it(tab, redis_down) -> None:
    runners = view(tab)
    runners._client = None  # the next read uses the closed URL
    tab.wait_until(lambda: runners.read_once and not runners.snapshot.redis_ok, timeout=15)
    tab.pump(2)
    assert text(tag("summary")) == "redis down"
    assert items(tag("running")) == ["(redis down)"]
    assert text(tag("detail")).startswith("redis down")
    assert runners.request("start", "alpha") is True
    tab.wait_until(lambda: not runners.in_flight, timeout=15)
    assert "Redis down" in runners.last_reply and "not sent" in runners.last_reply


@pytest.mark.canvas
def test_a_lifecycle_timeout_does_not_block_the_frame(redis_client, tab, monkeypatch) -> None:
    # No Supervisor: nobody answers. Shorten the lifecycle deadline.
    monkeypatch.setitem(rp.DEFAULT_TIMEOUT_MS, rp.LIFECYCLE, 800)
    runners = view(tab)
    assert runners.request("reload", "alpha")
    slowest = 0.0
    deadline = time.monotonic() + 10
    while runners.in_flight and time.monotonic() < deadline:
        t0 = time.monotonic()
        tab.pump(1)
        slowest = max(slowest, time.monotonic() - t0)
    assert not runners.in_flight
    assert slowest < 0.5, slowest
    assert "outcome is unknown" in runners.last_reply

