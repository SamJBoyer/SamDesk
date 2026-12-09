"""Issue Selector output ring: work order, command, and target.

The canvas tests cable real nodes on a viewer board and press the real
widgets; the press itself runs in the graph runner. The headless tests run the
model on a ``ModelHost`` (the fixtures of ``test_board_models``), as the runner
hosts it. Text-output delivery and WHEN ordering are covered there too:
``test_issue_selector_fires_when_after_the_text_output``,
``test_issue_selector_dispatches_the_work_order_before_when`` and
``test_issue_selector_a_press_that_does_not_send_fires_nothing``.
"""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from conftest import attach_factory, attach_git, signal_poll, wait_delivered
from samdesk_ui.cables import pin_tag
from samdesk_ui.layout import mux_click, mux_selected
from test_board_models import (  # noqa: F401 - host, server and claims are fixtures
    URL,
    WAIT,
    Recorder,
    _issue_board,
    claims,
    conn,
    host,
    server,
    state_of,
)

from issue_selector_model import IssueTicket

REPO_URL = "https://github.com/acme/widgets"


def _click_mux(tag_prefix: str) -> str:
    """Press the ring, the way a click on its handler does."""
    tag = f"{tag_prefix}::mux"
    assert dpg.does_item_exist(f"{tag}::handlers")
    return mux_click(tag)


def _seat(fake_gh, harness):
    """A dispatcher with one labeled issue and its repo cabled."""
    fake_gh.add_issue(41, "queued-ticket", "Do the thing.")
    gate = harness.drop("IssueSelector")
    attach_git(harness, gate, REPO_URL)
    signal_poll(gate)
    harness.wait_for_widget(gate, "ticket_btn_41")
    return gate


# --- the canvas: cables and presses reach the runner ------------------------------


@pytest.mark.canvas
@pytest.mark.redis
@pytest.mark.parametrize("branch", ["dev", "feature"])
def test_work_order_mode_writes_the_target_as_ref(
    fake_gh, harness, workorders, branch: str
) -> None:
    """Mode 1: the issue is the command, and the cabled branch is the work ref."""
    fake_gh.branches = ["dev", "feature"]
    fake_gh.default_branch = "main"
    fake_gh.add_issue(41, "queued-ticket", "Do the thing.")
    gate = harness.drop("IssueSelector")
    git = attach_git(harness, gate, REPO_URL)
    harness.wait_until(
        lambda: git.items("branch") == ["dev", "feature"],
        message="the branch list",
    )
    git.select("branch", branch)
    ok, note = harness.board.connect(
        pin_tag(git.tag_prefix, "target", "out"),
        pin_tag(gate.tag_prefix, "target", "in"),
    )
    assert ok, note
    harness.wait_until(
        lambda: branch in gate.get("status_text"), message="the status to name the target"
    )

    factory = attach_factory(harness, gate)
    signal_poll(gate)
    harness.wait_for_widget(gate, "ticket_btn_41")
    gate.click("ticket_btn_41")

    _order_id, fields = wait_delivered(harness, workorders, factory)
    assert fields["ref"] == branch
    assert fields["instructions"] == "Do the thing."
    assert fields["repo_url"] == REPO_URL
    harness.wait_until(
        lambda: not gate.exists("ticket_btn_41"), message="the sent ticket to leave"
    )


@pytest.mark.canvas
@pytest.mark.redis
def test_a_blank_target_cable_leaves_ref_empty(fake_gh, harness, workorders) -> None:
    """A TARGET cable that names no branch leaves ``ref`` empty, same as no cable."""
    fake_gh.branches = ["dev", "main"]
    fake_gh.default_branch = "main"
    fake_gh.add_issue(41, "queued-ticket", "Do the thing.")
    gate = harness.drop("IssueSelector")
    git = attach_git(harness, gate, REPO_URL)
    harness.wait_until(
        lambda: git.items("branch") == ["dev", "main"],
        message="the branch list",
    )
    assert git.get("branch") == ""
    ok, note = harness.board.connect(
        pin_tag(git.tag_prefix, "target", "out"),
        pin_tag(gate.tag_prefix, "target", "in"),
    )
    assert ok, note
    harness.settle()
    assert "factory picks the branch" in gate.get("status_text")

    factory = attach_factory(harness, gate)
    signal_poll(gate)
    harness.wait_for_widget(gate, "ticket_btn_41")
    gate.click("ticket_btn_41")

    _order_id, fields = wait_delivered(harness, workorders, factory)
    assert fields.get("ref", "") == ""


@pytest.mark.canvas
@pytest.mark.redis
def test_command_mode_press_claims_nothing(fake_gh, harness, workorders) -> None:
    """Mode 2 from the widgets: the ring click and the row press reach the runner.

    The text leaves on COMMAND (a real Work Order Stage takes the cable); the
    ticket stays and nothing is claimed.
    """
    gate = _seat(fake_gh, harness)
    assert _click_mux(gate.tag_prefix) == "command"
    harness.settle()
    assert harness.live_model(gate)._mode == "command"
    stage = harness.drop("WorkOrderStage")
    ok, note = harness.board.connect(
        pin_tag(gate.tag_prefix, "command", "out"),
        pin_tag(stage.tag_prefix, "command", "in"),
    )
    assert ok, note
    harness.settle()
    gate.click("ticket_btn_41")

    harness.wait_until(
        lambda: "COMMAND mode · sent #41" in gate.get("status_text"),
        message="the press to answer",
    )
    assert gate.exists("ticket_btn_41")
    assert workorders() == []
    assert harness.live_model(gate)._sessions.sent == {}


@pytest.mark.canvas
def test_switching_modes_breaks_cables(harness) -> None:
    gate = harness.drop("IssueSelector")
    stage = harness.drop("TaskStage")
    ok, note = harness.board.connect(
        pin_tag(gate.tag_prefix, "work_order", "out"),
        pin_tag(stage.tag_prefix, "work_order", "in"),
    )
    assert ok, note
    harness.settle()
    assert len(harness.board.cables.links) == 1

    assert _click_mux(gate.tag_prefix) == "command"
    harness.settle()
    assert harness.board.cables.links == {}
    assert harness.model.connections == []

    refused, refused_note = harness.board.connect(
        pin_tag(gate.tag_prefix, "work_order", "out"),
        pin_tag(stage.tag_prefix, "work_order", "in"),
    )
    assert refused is False
    assert "blocked" in refused_note

    sink = harness.drop("WorkOrderStage")
    ok, note = harness.board.connect(
        pin_tag(gate.tag_prefix, "command", "out"),
        pin_tag(sink.tag_prefix, "command", "in"),
    )
    assert ok, note
    harness.settle()
    assert _click_mux(gate.tag_prefix) == "target"
    harness.settle()
    assert harness.board.cables.links == {}


@pytest.mark.canvas
def test_the_selected_mode_persists(harness) -> None:
    from issue_selector_app import read_parameters

    gate = harness.drop("IssueSelector")
    _click_mux(gate.tag_prefix)
    harness.pump(1)
    assert mux_selected(f"{gate.tag_prefix}::mux") == ("command", "command")
    assert read_parameters(gate.tag_prefix)["MUX"] == "command"

    harness.board.save_graph()
    harness.load_graph(harness.model.path)
    restored = harness.driver_for("IssueSelector")
    assert mux_selected(f"{restored.tag_prefix}::mux") == ("command", "command")
    assert read_parameters(restored.tag_prefix)["MUX"] == "command"
    assert restored.get("status_text") == "COMMAND mode · needs REPO"


# --- headless: the model in each ring position --------------------------------------


@pytest.mark.parametrize(
    ("mode", "label"),
    [("work_order", "WORK_ORDER"), ("command", "COMMAND"), ("target", "TARGET")],
)
def test_a_press_without_repo_is_refused(host, mode: str, label: str) -> None:
    """With no REPO cable a press sends nothing and fires no WHEN, in every ring position."""
    model, _feed = _issue_board(host)
    sink = host.add_member("sink", "Recorder", Recorder).model
    host.connect(conn("gate", "when", "sink", "when", "when"))
    assert host.call("gate", "set_mode", {"mode": mode}) == mode
    host.start()
    assert state_of(host, "gate")["status"] == f"{label} mode · needs REPO"

    model._sync_tickets([IssueTicket(41, "queued-ticket", "Do the thing.", "")])
    assert host.call("gate", "SEND_TICKETS", {"ticket_id": "41"}) is False

    assert [row["id"] for row in host.call("gate", "LIST_TICKETS")] == ["41"]
    assert state_of(host, "gate")["status"] == f"{label} mode · needs REPO"
    assert sink.events == []
    assert model._sessions.sent == {}


@pytest.mark.parametrize(("mode", "label"), [("command", "COMMAND"), ("target", "TARGET")])
def test_a_text_press_leaves_the_ticket_for_the_next_poll(
    fake_gh, host, claims, mode: str, label: str
) -> None:
    """Modes 2 and 3 claim nothing, so the next poll still lists the ticket."""
    _table, seen = claims
    fake_gh.add_issue(41, "queued-ticket", "Do the thing.")
    _model, feed = _issue_board(host)
    sink = host.add_member("sink", "Recorder", Recorder).model
    host.call("gate", "set_mode", {"mode": mode})
    host.connect(conn("gate", mode, "sink", mode, mode))
    feed.put("repo", URL)
    host.start()
    host.call("gate", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: state_of(host, "gate")["rows"], timeout=WAIT)

    assert host.call("gate", "SEND_TICKETS", {"ticket_id": "41"}) is True
    assert state_of(host, "gate")["status"] == f"{label} mode · sent #41"
    assert [event[1] for event in sink.events] == [mode]

    host.call("gate", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: len(seen) == 2, timeout=WAIT)
    assert host.scheduler.run_until(
        lambda: "Connected" in state_of(host, "gate")["status"], timeout=WAIT
    )
    assert [row["id"] for row in host.call("gate", "LIST_TICKETS")] == ["41"]
    assert seen == [set(), set()], "a text press must not hand the claims reader an order"
