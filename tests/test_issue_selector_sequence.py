"""Issue Selector layout and the POLL cable that refreshes the git remote."""

from __future__ import annotations

import contextlib
import time

import pytest
from conftest import attach_git, signal_poll
from samdesk_ui.cables import emit_when, pin_tag
from samdesk_contracts.human_gate import LABEL_AGENT_READY
from samdesk_canvas.testing import FakeGh
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import work as work_wire
from issue_selector_app import (
    IssueSelector,
    poll_remote,
)

REPO_URL = "https://github.com/acme/widgets"


def test_saved_depth_and_label_come_from_parameters() -> None:
    node = IssueSelector({"ISSUE_LABEL": "docs", "MAX_DEPTH": "5"})
    assert node._label == "docs"
    assert node._max_depth == 5


def _open_context():
    import dearpygui.dearpygui as dpg

    dpg.create_context()
    return dpg


@pytest.mark.canvas
def test_below_capacity_submission_seats_every_ticket() -> None:
    """Fewer tickets than MAX_DEPTH all land, and the well keeps the reserved depth."""
    from issue_selector_app import IssueTicket

    dpg = _open_context()
    try:
        node = IssueSelector({"MAX_DEPTH": "5"})
        node._sync_tickets(
            [IssueTicket(n, f"ticket {n}", "body", "") for n in range(1, 4)]
        )
        assert sorted(node._rows) == [1, 2, 3]
        assert node._visible_rows() == 5
    finally:
        dpg.destroy_context()


@pytest.mark.canvas
def test_at_capacity_submission_scrolls_like_merge_resolver() -> None:
    """A poll past MAX_DEPTH still seats every ticket; the well stops growing.

    Merge Resolver does not drop, block, or reject the overflow. The visible
    queue cannot grow past the cap, and the extra rows scroll.
    """
    from issue_selector_app import DEFAULT_DEPTH, MAX_DEPTH_LIMIT, IssueTicket

    assert DEFAULT_DEPTH == 2
    assert MAX_DEPTH_LIMIT == 20
    dpg = _open_context()
    try:
        node = IssueSelector({"MAX_DEPTH": "5"})
        node._sync_tickets(
            [IssueTicket(n, f"ticket {n}", "body", "") for n in range(1, 8)]
        )
        assert len(node._rows) == 7
        assert node._visible_rows() == 5
    finally:
        dpg.destroy_context()


def test_poll_remote_wakes_the_fetch() -> None:
    node = IssueSelector()
    assert not node._wake.is_set()
    node.poll_remote()
    assert node._wake.is_set()
    poll_remote("missing")


def _settle(redis_client, issue: int, status: str, *, input: str = "test-factory") -> str:
    """A WORK hash for ``issue`` and the CLOUDFINISHED entry that ended it."""
    order_id = cloud_wire.new_order_id()
    # Nothing subscribes to the input here, so dispatch_work reports the order as
    # undelivered. The WORK hash it wrote is all this helper needs.
    with contextlib.suppress(work_wire.WorkUndelivered):
        work_wire.dispatch_work(
            redis_client,
            input,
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
def test_failed_row_stays_and_names_the_reason(fake_gh, harness, redis_client) -> None:
    """A failed run comes back as the same issue. The tooltip names why. No lamp."""
    fake_gh.add_issue(41, "ready-one", "Do it.")
    fake_gh.add_issue(9, "broke", "Did not.")
    _settle(redis_client, 9, cloud_wire.STATUS_STARTUP_ERROR)

    gate = harness.drop("IssueSelector")
    attach_git(harness, gate, REPO_URL)
    signal_poll(gate)

    harness.wait_for_widget(gate, "ticket_btn_41")
    harness.wait_for_widget(gate, "ticket_fail_9")
    assert gate.exists("ticket_btn_9")
    assert not gate.exists("ticket_lamp_9")
    assert not gate.exists("ticket_lamp_41")
    assert not gate.exists("ticket_fail_41")
    assert "could not start" in gate.get("ticket_btn_9::tip_text")
    assert "broke" in gate.get("ticket_btn_9::tip_text")


def _node_on(redis_client) -> IssueSelector:
    node = IssueSelector()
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


def test_the_board_refuses_to_guess_when_redis_is_unreachable(monkeypatch) -> None:
    import samdesk_contracts.human_gate as human_gate

    gh = FakeGh()
    gh.add_issue(41, "free", "Do it.")
    # Port 1 never listens, whatever Redis the test run has fenced.
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")
    node = IssueSelector()
    assert node._redis is None
    with gh.install(human_gate):
        ok, tickets, err = node._fetch_labeled("acme", "widgets", LABEL_AGENT_READY)
    assert not ok and tickets == []
    assert "Redis" in err


@pytest.mark.canvas
def test_layout_is_one_list_with_the_mux_pins(harness) -> None:
    gate = harness.drop("IssueSelector")
    assert gate.exists("label_combo")
    assert gate.exists("ticket_scroll")
    assert gate.exists("mux")
    assert gate.exists("repo.in")
    assert gate.exists("target.in")
    assert gate.exists("when.in")
    assert gate.exists("work_order.out")
    assert gate.exists("command.out")
    assert gate.exists("target.out")
    assert not gate.exists("why.out")
    assert not gate.exists("sequence_scroll")
    assert gate.exists("max_depth")


@pytest.mark.canvas
def test_when_cable_fetches_the_remote(
    fake_gh, harness, redis_client
) -> None:
    """A parked fetch stays idle until a WHEN cable fires."""
    from issue_selector_app import _LIVE

    fake_gh.add_issue(41, "queued-ticket", "Do the thing.")

    gate = harness.drop("IssueSelector")
    attach_git(harness, gate, REPO_URL)
    harness.pump(2)
    assert "Connected" not in gate.get("status_text")
    assert "factory picks the branch" in gate.get("status_text")

    output = harness.drop("Pulse")
    src = pin_tag(output.tag_prefix, "when", "out")
    dst = pin_tag(gate.tag_prefix, "when", "in")
    harness.board.on_link("graph_editor", (src, dst))
    assert harness.board.cables.connected(dst)
    assert "linked" in harness.board.cables.last_note
    linked = next(link for link in harness.board.cables.links.values() if link.dst == dst)
    assert linked.kind == "when"

    git = harness.drop("GhAccessNode")
    before = len(harness.board.cables.links)
    harness.board.on_link(
        "graph_editor", (pin_tag(git.tag_prefix, "repo", "out"), dst)
    )
    assert len(harness.board.cables.links) == before
    assert "blocked" in harness.board.cables.last_note

    node = _LIVE[gate.tag_prefix]
    node._sync_url_from_connection()
    assert node._current_repo_url == REPO_URL
    emit_when(output.tag_prefix)

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        node._on_frame()
        if gate.exists("ticket_btn_41"):
            break
        time.sleep(0.05)

    assert gate.exists("ticket_btn_41")
    assert "Connected" in gate.get("status_text")
    assert "WORK_ORDER mode" in gate.get("status_text")
    harness.board.cables.clear_links()


@pytest.mark.canvas
def test_when_cable_fires_the_when_input(harness) -> None:
    """A when cable fires Issue Selector's when input, which calls poll_remote."""
    from issue_selector_app import _LIVE

    gate = harness.drop("IssueSelector")
    output = harness.drop("Pulse")
    src = pin_tag(output.tag_prefix, "when", "out")
    dst = pin_tag(gate.tag_prefix, "when", "in")
    harness.board.on_link("graph_editor", (src, dst))
    assert harness.board.cables.connected(dst)
    assert "linked" in harness.board.cables.last_note

    node = _LIVE[gate.tag_prefix]
    emit_when(output.tag_prefix)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        node._on_frame()
        if "needs REPO" in gate.get("status_text"):
            break
        time.sleep(0.02)
    assert gate.get("status_text") == "WORK_ORDER mode · needs REPO"
    harness.board.cables.clear_links()


@pytest.mark.canvas
def test_the_first_git_url_keeps_the_board(monkeypatch) -> None:
    """Cabling git records the URL. It does not wipe rows or fetch."""
    from issue_selector_app import IssueTicket

    dpg = _open_context()
    try:
        node = IssueSelector()
        node._rows[41] = IssueTicket(41, "queued", "body", "")
        monkeypatch.setattr(
            "samdesk_ui.board.connected_repo", lambda _tag: REPO_URL
        )
        node._sync_url_from_connection()
        assert node._current_repo_url == REPO_URL
        assert 41 in node._rows
    finally:
        dpg.destroy_context()


@pytest.mark.canvas
def test_a_poll_for_the_previous_repo_does_not_repaint(monkeypatch) -> None:
    """Moving the gh cable clears the board and drops a late result for the old URL.

    A message with no URL still applies. Previews feed the board that way.
    """
    from samdesk_contracts.chrome import STATUS_OK
    from issue_selector_app import IssueTicket

    dpg = _open_context()
    try:
        node = IssueSelector()
        other = "https://github.com/acme/other"
        node._current_repo_url = REPO_URL
        node._rows[41] = IssueTicket(41, "old", "body", REPO_URL)
        labels: list[list[str]] = []
        statuses: list[str] = []
        node._set_label_items = labels.append
        node._set_status = lambda text, color: statuses.append(text)
        monkeypatch.setattr(
            "samdesk_ui.board.connected_repo", lambda _tag: other
        )

        node._sync_url_from_connection()
        assert node._current_repo_url == other
        assert node._rows == {}
        assert statuses == ["WORK_ORDER mode · factory picks the branch"]

        node._ui_queue.put(
            ("sync", [IssueTicket(41, "old", "body", REPO_URL)], REPO_URL)
        )
        node._ui_queue.put(
            ("status", "Connected — 1 agent-ready issue(s)", STATUS_OK, REPO_URL)
        )
        node._ui_queue.put(("labels", ["docs"], REPO_URL))
        node._drain_ui_queue()
        assert node._rows == {}
        assert labels == []
        assert statuses == ["WORK_ORDER mode · factory picks the branch"]

        fresh = IssueTicket(7, "new", "body", other)
        node._ui_queue.put(("sync", [fresh], other))
        node._ui_queue.put(("status", "Connected — 1 agent-ready issue(s)", STATUS_OK, other))
        node._ui_queue.put(("labels", ["docs"], other))
        node._drain_ui_queue()
        assert list(node._rows) == [7]
        assert labels == [["docs"]]
        assert statuses[-1].startswith("Connected")

        preview = IssueTicket(8, "preview", "body", "")
        node._ui_queue.put(("sync", [preview]))
        node._ui_queue.put(("status", "Idle", STATUS_OK))
        node._drain_ui_queue()
        assert list(node._rows) == [8]
        assert statuses[-1] == "Idle"

        monkeypatch.setattr(
            "samdesk_ui.board.connected_repo", lambda _tag: ""
        )
        node._sync_url_from_connection()
        assert node._current_repo_url == ""
        assert node._rows == {}
        assert statuses[-1] == "WORK_ORDER mode · needs REPO"
    finally:
        dpg.destroy_context()


@pytest.mark.canvas
def test_switching_repos_clears_tickets_before_the_next_poll(
    fake_gh, harness, redis_client
) -> None:
    """The old repo's tickets leave when the cable moves, not on the next poll."""
    from issue_selector_app import IssueTicket, _LIVE

    fake_gh.add_issue(41, "queued-ticket", "Do the thing.")
    gate = harness.drop("IssueSelector")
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
    assert "factory picks the branch" in gate.get("status_text")
    assert "Connected" not in gate.get("status_text")
