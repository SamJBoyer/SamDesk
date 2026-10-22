"""WorkDispatcher layout and the POLL cable that refreshes the git remote."""

from __future__ import annotations

import time

import pytest
from conftest import attach_git, signal_poll
from samdesk_contracts.cables import add_poll_pin, emit_poll, emit_wildcard, pin_tag
from samdesk_contracts.human_gate import LABEL_AGENT_READY
from samdesk_contracts.testing import FakeGh
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import work as work_wire
from work_dispatcher_app import (
    WorkDispatcher,
    poll_remote,
    resolve_model,
)

REPO_URL = "https://github.com/acme/widgets"


def test_saved_depth_and_label_come_from_parameters() -> None:
    node = WorkDispatcher({"ISSUE_LABEL": "docs", "MAX_DEPTH": "5"})
    assert node._label == "docs"
    assert node._max_depth == 5


def _open_context():
    import dearpygui.dearpygui as dpg

    dpg.create_context()
    return dpg


def test_below_capacity_submission_seats_every_ticket() -> None:
    """Fewer tickets than MAX_DEPTH all land, and the well shrinks to them."""
    from work_dispatcher_app import IssueTicket

    dpg = _open_context()
    try:
        node = WorkDispatcher({"MAX_DEPTH": "5"})
        node._sync_tickets(
            [IssueTicket(n, f"ticket {n}", "body", "") for n in range(1, 4)]
        )
        assert sorted(node._tickets) == [1, 2, 3]
        assert node._visible_rows() == 3
    finally:
        dpg.destroy_context()


def test_at_capacity_submission_scrolls_like_merge_manager() -> None:
    """A poll past MAX_DEPTH still seats every ticket; the well stops growing.

    Merge Manager does not drop, block, or reject the overflow. The visible
    queue cannot grow past the cap, and the extra rows scroll.
    """
    from work_dispatcher_app import DEFAULT_DEPTH, MAX_DEPTH_LIMIT, IssueTicket

    assert DEFAULT_DEPTH == 2
    assert MAX_DEPTH_LIMIT == 20
    dpg = _open_context()
    try:
        node = WorkDispatcher({"MAX_DEPTH": "5"})
        node._sync_tickets(
            [IssueTicket(n, f"ticket {n}", "body", "") for n in range(1, 8)]
        )
        assert len(node._tickets) == 7
        assert node._visible_rows() == 5
    finally:
        dpg.destroy_context()


def test_poll_remote_wakes_the_fetch() -> None:
    node = WorkDispatcher()
    assert not node._wake.is_set()
    node.poll_remote()
    assert node._wake.is_set()
    poll_remote("missing")


def test_model_levels_map_onto_wire_ids() -> None:
    assert resolve_model("low") == "composer-2.5"
    assert resolve_model("medium") == "grok-4.7"
    assert resolve_model("high") == "claude-opus-5-5"
    assert resolve_model("opus-5") == "claude-opus-5"
    assert resolve_model("grok-4.7") == "grok-4.7"


def _settle(redis_client, issue: int, status: str, *, sink: str = "test-factory") -> str:
    """A WORK hash for ``issue`` and the CLOUDFINISHED entry that ended it."""
    order_id = cloud_wire.new_order_id()
    work_wire.dispatch_work(
        redis_client,
        sink,
        {
            "order_id": order_id,
            "repo_url": REPO_URL,
            "title": "t",
            "instructions": "i",
            "issue": str(issue),
        },
    )
    redis_client.xadd(
        cloud_wire.CLOUDFINISHED_STREAM,
        cloud_wire.cloudfinished_fields(order_id=order_id, status=status),
    )
    return order_id


@pytest.mark.canvas
def test_failed_row_shows_a_failure_dot(fake_gh, harness, redis_client) -> None:
    """A failed ticket stays on the board. The reason is on the tooltip, not a lamp."""
    import dearpygui.dearpygui as dpg

    fake_gh.add_issue(41, "ready-one", "Do it.")
    fake_gh.add_issue(9, "broke", "Did not.")
    _settle(redis_client, 9, cloud_wire.STATUS_STARTUP_ERROR)

    gate = harness.drop("work_dispatcher")
    attach_git(harness, gate, REPO_URL)
    signal_poll(gate)

    harness.wait_for_widget(gate, "ticket_btn_41")
    harness.wait_for_widget(gate, "ticket_fail_9")
    assert gate.exists("ticket_btn_9")
    assert not gate.exists("ticket_fail_41")
    assert not gate.exists("ticket_lamp_9")
    assert "could not start" in dpg.get_value(f"{gate.tag('ticket_btn_9')}::tip_text")


def _node_on(redis_client) -> WorkDispatcher:
    node = WorkDispatcher()
    node._redis = redis_client
    return node


@pytest.mark.redis
def test_failed_tickets_join_the_list_with_the_reason(redis_client) -> None:
    import samdesk_contracts.human_gate as human_gate

    gh = FakeGh()
    gh.add_issue(41, "ready-one", "Do it.")
    gh.add_issue(9, "broke", "Did not.")
    _settle(redis_client, 9, cloud_wire.STATUS_STARTUP_ERROR)
    node = _node_on(redis_client)
    with gh.install(human_gate):
        ok, tickets, err = node._fetch_labeled("acme", "widgets", LABEL_AGENT_READY)
    assert ok and not err
    by_id = {ticket.id: ticket for ticket in tickets}
    assert by_id[41].failed is False
    assert by_id[9].failed is True
    assert by_id[9].reason == "could not start"


@pytest.mark.redis
def test_taken_tickets_are_not_offered_and_a_fetch_never_writes_to_github(
    redis_client,
) -> None:
    import samdesk_contracts.human_gate as human_gate

    gh = FakeGh()
    gh.add_issue(41, "free", "Do it.")
    gh.add_issue(42, "taken", "Someone has it.")
    gh.add_issue(43, "cancelled", "Was rejected.")
    redis_client.hset(
        cloud_wire.cloudrun_key("bc-live"),
        mapping=cloud_wire.cloudrun_fields(
            order_id="ord-live",
            repo_url=REPO_URL,
            title="taken",
            status=cloud_wire.STATUS_RUNNING,
            issue="42",
            repo="acme/widgets",
        ),
    )
    _settle(redis_client, 43, cloud_wire.STATUS_CANCELLED)
    node = _node_on(redis_client)
    with gh.install(human_gate):
        ok, tickets, err = node._fetch_labeled("acme", "widgets", LABEL_AGENT_READY)
    assert ok and not err
    assert sorted(ticket.id for ticket in tickets) == [41, 43]
    assert all(not ticket.failed for ticket in tickets)
    assert all(method == "GET" for method, _path, _query, _body in gh.calls)


def test_the_board_refuses_to_guess_when_redis_is_unreachable() -> None:
    import samdesk_contracts.human_gate as human_gate

    gh = FakeGh()
    gh.add_issue(41, "free", "Do it.")
    node = WorkDispatcher()
    assert node._redis is None
    with gh.install(human_gate):
        ok, tickets, err = node._fetch_labeled("acme", "widgets", LABEL_AGENT_READY)
    assert not ok and tickets == []
    assert "Redis" in err


@pytest.mark.canvas
def test_layout_is_one_list_with_three_pins(harness) -> None:
    gate = harness.drop("work_dispatcher")
    assert gate.exists("label_combo")
    assert gate.exists("ticket_scroll")
    assert gate.exists("git.in")
    assert gate.exists("poll.in")
    assert gate.exists("work.out")
    assert not gate.exists("sequence_scroll")
    assert gate.exists("max_depth")


@pytest.mark.canvas
def test_poll_cable_fetches_the_remote_when_triggered(
    fake_gh, harness, redis_client
) -> None:
    """A parked poll loop stays idle until a POLL cable fires."""
    from work_dispatcher_app import _LIVE

    fake_gh.add_issue(41, "queued-ticket", "Do the thing.")

    gate = harness.drop("work_dispatcher")
    attach_git(harness, gate, REPO_URL)
    harness.pump(2)
    assert gate.get("status_text") == "Idle"

    source = harness.drop("pulse")
    add_poll_pin(source.tag_prefix, role="out", node="pulse", caption="")
    src = pin_tag(source.tag_prefix, "poll", "out")
    dst = pin_tag(gate.tag_prefix, "poll", "in")
    harness.board.on_link("graph_editor", (src, dst))
    assert harness.board.cables.connected(dst)
    assert "linked" in harness.board.cables.last_note

    git = harness.drop("git")
    before = len(harness.board.cables.links)
    harness.board.on_link(
        "graph_editor", (pin_tag(git.tag_prefix, "git", "out"), dst)
    )
    assert len(harness.board.cables.links) == before
    assert "blocked" in harness.board.cables.last_note

    node = _LIVE[gate.tag_prefix]
    node._sync_url_from_connection()
    assert node._current_repo_url == REPO_URL
    emit_poll(source.tag_prefix)

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        node._on_frame()
        if gate.exists("ticket_btn_41"):
            break
        time.sleep(0.05)

    assert gate.exists("ticket_btn_41")
    assert gate.get("status_text").startswith("Connected")
    harness.board.cables.clear_links()


@pytest.mark.canvas
def test_wildcard_cable_fires_the_poll_sink(harness) -> None:
    """Pulse's wildcard output is allowed to wake WorkDispatcher's poll sink."""
    from work_dispatcher_app import _LIVE

    gate = harness.drop("work_dispatcher")
    source = harness.drop("pulse")
    src = pin_tag(source.tag_prefix, "wildcard", "out")
    dst = pin_tag(gate.tag_prefix, "poll", "in")
    harness.board.on_link("graph_editor", (src, dst))
    assert harness.board.cables.connected(dst)
    assert "linked" in harness.board.cables.last_note

    node = _LIVE[gate.tag_prefix]
    emit_wildcard(source.tag_prefix)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        node._on_frame()
        if gate.get("status_text") == "No Git connection":
            break
        time.sleep(0.02)
    assert gate.get("status_text") == "No Git connection"
    harness.board.cables.clear_links()


def test_the_first_git_url_keeps_the_board(monkeypatch) -> None:
    """Cabling git records the URL. It does not wipe rows or fetch."""
    from work_dispatcher_app import IssueTicket

    dpg = _open_context()
    try:
        node = WorkDispatcher()
        node._tickets[41] = IssueTicket(41, "queued", "body", "")
        monkeypatch.setattr(
            "work_dispatcher_app.connected_git_url", lambda _tag: REPO_URL
        )
        node._sync_url_from_connection()
        assert node._current_repo_url == REPO_URL
        assert 41 in node._tickets
    finally:
        dpg.destroy_context()


def test_a_poll_for_the_previous_repo_does_not_repaint(monkeypatch) -> None:
    """Moving the GIT cable clears the board and drops a late result for the old URL.

    A message with no URL still applies. Previews feed the board that way.
    """
    from samdesk_contracts.chrome import STATUS_OK
    from work_dispatcher_app import IssueTicket

    dpg = _open_context()
    try:
        node = WorkDispatcher()
        other = "https://github.com/acme/other"
        node._current_repo_url = REPO_URL
        node._tickets[41] = IssueTicket(41, "old", "body", REPO_URL)
        labels: list[list[str]] = []
        statuses: list[str] = []
        node._set_label_items = labels.append
        node._set_status = lambda text, color: statuses.append(text)
        monkeypatch.setattr(
            "work_dispatcher_app.connected_git_url", lambda _tag: other
        )

        node._sync_url_from_connection()
        assert node._current_repo_url == other
        assert node._tickets == {}
        assert statuses == ["Idle"]

        node._ui_queue.put(
            ("sync", [IssueTicket(41, "old", "body", REPO_URL)], REPO_URL)
        )
        node._ui_queue.put(
            ("status", "Connected — 1 agent-ready issue(s)", STATUS_OK, REPO_URL)
        )
        node._ui_queue.put(("labels", ["docs"], REPO_URL))
        node._drain_ui_queue()
        assert node._tickets == {}
        assert labels == []
        assert statuses == ["Idle"]

        fresh = IssueTicket(7, "new", "body", other)
        node._ui_queue.put(("sync", [fresh], other))
        node._ui_queue.put(("status", "Connected — 1 agent-ready issue(s)", STATUS_OK, other))
        node._ui_queue.put(("labels", ["docs"], other))
        node._drain_ui_queue()
        assert list(node._tickets) == [7]
        assert labels == [["docs"]]
        assert statuses[-1].startswith("Connected")

        preview = IssueTicket(8, "preview", "body", "")
        node._ui_queue.put(("sync", [preview]))
        node._ui_queue.put(("status", "Idle", STATUS_OK))
        node._drain_ui_queue()
        assert list(node._tickets) == [8]
        assert statuses[-1] == "Idle"

        monkeypatch.setattr(
            "work_dispatcher_app.connected_git_url", lambda _tag: ""
        )
        node._sync_url_from_connection()
        assert node._current_repo_url == ""
        assert node._tickets == {}
        assert statuses[-1] == "No Git connection"
    finally:
        dpg.destroy_context()


@pytest.mark.canvas
def test_switching_repos_clears_tickets_before_the_next_poll(
    fake_gh, harness, redis_client
) -> None:
    """The old repo's tickets leave when the cable moves, not on the next poll."""
    from work_dispatcher_app import IssueTicket, _LIVE

    fake_gh.add_issue(41, "queued-ticket", "Do the thing.")
    gate = harness.drop("work_dispatcher")
    git = attach_git(harness, gate, REPO_URL)
    signal_poll(gate)
    harness.wait_for_widget(gate, "ticket_btn_41")

    other = "https://github.com/acme/other"
    git.type_into("git_url", other)
    inst = _LIVE[gate.tag_prefix]
    inst._ui_queue.put(
        ("sync", [IssueTicket(41, "queued-ticket", "Do the thing.", REPO_URL)], REPO_URL)
    )
    harness.pump(3)

    assert inst._current_repo_url == other
    assert not gate.exists("ticket_btn_41")
    assert gate.get("status_text") == "Idle"
