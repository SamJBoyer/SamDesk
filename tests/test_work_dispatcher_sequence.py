"""WorkDispatcher layout and the POLL cable that refreshes the git remote."""

from __future__ import annotations

import time

import pytest
from conftest import attach_git, signal_poll
from megadesk_contracts.cables import add_poll_pin, emit_poll, emit_wildcard, pin_tag
from megadesk_contracts.human_gate import (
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
    """A failed ticket stays on the board, marked, and can be clicked again."""
    fake_gh.add_issue(41, "ready-one", "Do it.")
    fake_gh.add_issue(9, "broke", "Did not.", labels=("agent-failed",))
    fake_gh.comments[9] = ["agent-failed: could not start"]

    gate = harness.drop("work_dispatcher")
    attach_git(harness, gate, REPO_URL)
    signal_poll(gate)

    harness.wait_for_widget(gate, "ticket_btn_41")
    harness.wait_for_widget(gate, "ticket_fail_9")
    assert gate.exists("ticket_btn_9")
    assert not gate.exists("ticket_fail_41")


def test_a_clicked_ticket_returns_after_the_label_moves() -> None:
    from work_dispatcher_app import IssueTicket, _board_rows, _status_note

    ready = IssueTicket(41, "ready-one", "Do it.", "")
    failed = IssueTicket(
        9, "broke", "Did not.", "", failed=True, reason="agent-failed: could not start"
    )
    visible, hidden, reasons = _board_rows([ready], {41}, {41: ""})
    assert visible == []
    assert hidden == {41}

    visible, hidden, reasons = _board_rows([], hidden, reasons)
    assert 41 not in hidden
    visible, hidden, reasons = _board_rows([ready], hidden, reasons)
    assert [ticket.id for ticket in visible] == [41]

    visible, hidden, reasons = _board_rows(
        [failed], {9}, {9: "agent-failed: could not start"}
    )
    assert visible == []
    again = IssueTicket(
        9, "broke", "Did not.", "", failed=True, reason="agent-failed: run failed"
    )
    visible, _hidden, _reasons = _board_rows([again], hidden, reasons)
    assert [ticket.id for ticket in visible] == [9]

    note = _status_note("agent-ready", [ready, failed])
    assert note == "Connected — 1 agent-ready issue(s), 1 agent-failed"
    assert _status_note("agent-failed", [failed, again]) == (
        "Connected — 2 agent-failed issue(s)"
    )


def test_agent_failed_tickets_join_the_list_with_the_reason() -> None:
    import megadesk_contracts.human_gate as human_gate

    gh = FakeGh()
    gh.add_issue(41, "ready-one", "Do it.")
    gh.add_issue(9, "broke", "Did not.", labels=("agent-failed",))
    gh.comments[9] = ["agent-failed: could not start"]
    node = WorkDispatcher()
    with gh.install(human_gate):
        ok, tickets, err = node._fetch_labeled("acme", "widgets", LABEL_AGENT_READY)
    assert ok and not err
    by_id = {ticket.id: ticket for ticket in tickets}
    assert by_id[41].failed is False
    assert by_id[9].failed is True
    assert "could not start" in by_id[9].reason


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
    assert not gate.exists("max_depth")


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
    harness.engine.on_link("graph_editor", (src, dst))
    assert harness.engine.cables.connected(dst)
    assert "linked" in harness.engine.cables.last_note

    git = harness.drop("git")
    before = len(harness.engine.cables.links)
    harness.engine.on_link(
        "graph_editor", (pin_tag(git.tag_prefix, "git", "out"), dst)
    )
    assert len(harness.engine.cables.links) == before
    assert "blocked" in harness.engine.cables.last_note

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
    harness.engine.cables.clear_links()


@pytest.mark.canvas
def test_wildcard_cable_fires_the_poll_sink(harness) -> None:
    """Pulse's wildcard output is allowed to wake WorkDispatcher's poll sink."""
    from work_dispatcher_app import _LIVE

    gate = harness.drop("work_dispatcher")
    source = harness.drop("pulse")
    src = pin_tag(source.tag_prefix, "wildcard", "out")
    dst = pin_tag(gate.tag_prefix, "poll", "in")
    harness.engine.on_link("graph_editor", (src, dst))
    assert harness.engine.cables.connected(dst)
    assert "linked" in harness.engine.cables.last_note

    node = _LIVE[gate.tag_prefix]
    emit_wildcard(source.tag_prefix)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        node._on_frame()
        if gate.get("status_text") == "No Git connection":
            break
        time.sleep(0.02)
    assert gate.get("status_text") == "No Git connection"
    harness.engine.cables.clear_links()
