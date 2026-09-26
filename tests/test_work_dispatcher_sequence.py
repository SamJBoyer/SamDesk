"""WorkDispatcher layout and the POLL cable that refreshes the git remote."""

from __future__ import annotations

import time

import pytest
from conftest import attach_git, signal_poll
from megadesk_contracts.cables import add_poll_pin, emit_poll, emit_wildcard, pin_tag
from megadesk_contracts.human_gate import (
    LABEL_AGENT_FAILED,
    LABEL_AGENT_READY,
    LABEL_IN_PROGRESS,
    relabel_issue,
)
from megadesk_contracts.testing import FakeGh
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
    assert resolve_model("medium") == "grok-4.7-xhigh"
    assert resolve_model("high") == "claude-opus-5-5-high"
    assert resolve_model("opus-5") == "claude-opus-5"
    assert resolve_model("grok-4.7-xhigh") == "grok-4.7-xhigh"


@pytest.mark.canvas
def test_agent_failed_row_shows_a_failure_dot(fake_gh, harness) -> None:
    """agent-failed stays off the board until that label is the target."""
    fake_gh.labels = ["agent-ready", "agent-failed"]
    fake_gh.add_issue(41, "ready-one", "Do it.")
    fake_gh.add_issue(9, "broke", "Did not.", labels=("agent-failed",))
    fake_gh.comments[9] = ["agent-failed: could not start"]

    gate = harness.drop("work_dispatcher")
    attach_git(harness, gate, REPO_URL)
    signal_poll(gate)

    harness.wait_for_widget(gate, "ticket_btn_41")
    assert not gate.exists("ticket_btn_9")
    assert not gate.exists("ticket_fail_9")

    harness.wait_until(
        lambda: "agent-failed" in gate.items("label_combo"),
        message="the label dropdown to include agent-failed",
    )
    gate.select("label_combo", "agent-failed")
    signal_poll(gate)

    harness.wait_for_widget(gate, "ticket_fail_9")
    assert gate.exists("ticket_btn_9")
    assert not gate.exists("ticket_btn_41")
    assert not gate.exists("ticket_fail_41")


def test_only_the_target_label_is_listed() -> None:
    """agent-failed is not mixed into a different target."""
    import megadesk_contracts.human_gate as human_gate

    gh = FakeGh()
    gh.add_issue(41, "ready-one", "Do it.")
    gh.add_issue(50, "docs-one", "Write it.", labels=("docs",))
    gh.add_issue(9, "broke", "Did not.", labels=("agent-failed",))
    gh.comments[9] = ["agent-failed: could not start"]
    node = WorkDispatcher()
    with gh.install(human_gate):
        ok, ready, err = node._fetch_labeled("acme", "widgets", LABEL_AGENT_READY)
        assert ok and not err
        ok, docs, err = node._fetch_labeled("acme", "widgets", "docs")
        assert ok and not err
        ok, failed, err = node._fetch_labeled("acme", "widgets", LABEL_AGENT_FAILED)
    assert ok and not err
    assert {ticket.id for ticket in ready} == {41}
    assert ready[0].failed is False
    assert {ticket.id for ticket in docs} == {50}
    assert {ticket.id for ticket in failed} == {9}
    assert failed[0].failed is True
    assert "could not start" in failed[0].reason


def test_relabel_issue_swaps_agent_ready_for_in_progress() -> None:
    gh = FakeGh()
    gh.add_issue(41, "x")
    ok, err = relabel_issue("acme", "widgets", 41, api=gh)
    assert ok and not err
    assert LABEL_IN_PROGRESS in gh.issues[0].labels
    assert LABEL_AGENT_READY not in gh.issues[0].labels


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
def test_poll_cable_fetches_the_remote_when_triggered(fake_gh, harness) -> None:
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
