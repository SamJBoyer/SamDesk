"""Ticket Dispatcher output ring: work order, command, and target."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from conftest import attach_factory, attach_git, signal_poll, wait_delivered
from samdesk_ui.cables import (
    add_command_pin,
    add_target_pin,
    connected_command,
    connected_target,
    pin_tag,
)
from samdesk_ui.layout import mux_click, mux_selected

pytestmark = pytest.mark.canvas

REPO_URL = "https://github.com/acme/widgets"


def _click_mux(tag_prefix: str) -> str:
    """Press the ring, the way a click on its handler does."""
    tag = f"{tag_prefix}::mux"
    assert dpg.does_item_exist(f"{tag}::handlers")
    return mux_click(tag)


def _string_sink() -> str:
    """A node with COMMAND and TARGET sinks, so a broadcast has somewhere to land."""
    from samdesk_canvas.board.samdesk_member import NODE_EDITOR

    tag = "samdesk::mode-sink"
    if not dpg.does_item_exist(tag):
        dpg.add_node(label="sink", parent=NODE_EDITOR, tag=tag, pos=(720, 40))
    add_command_pin(tag, role="in", node="Sink", caption="")
    add_target_pin(tag, role="in", node="Sink", caption="")
    return tag


def _seat(fake_gh, harness):
    """A dispatcher with one labeled issue and its repo cabled."""
    fake_gh.add_issue(41, "queued-ticket", "Do the thing.")
    gate = harness.drop("TicketDispatcher")
    attach_git(harness, gate, REPO_URL)
    signal_poll(gate)
    harness.wait_for_widget(gate, "ticket_btn_41")
    return gate


@pytest.mark.redis
@pytest.mark.parametrize("branch", ["dev", "feature"])
def test_work_order_mode_writes_the_target_as_ref(
    fake_gh, harness, workorders, branch: str
) -> None:
    """Mode 1: the issue is the command, and the cabled branch is the work ref."""
    fake_gh.branches = ["dev", "feature"]
    fake_gh.default_branch = "main"
    fake_gh.add_issue(41, "queued-ticket", "Do the thing.")
    gate = harness.drop("TicketDispatcher")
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
    harness.pump(2)
    assert branch in gate.get("status_text")

    factory = attach_factory(harness, gate)
    signal_poll(gate)
    harness.wait_for_widget(gate, "ticket_btn_41")
    gate.click("ticket_btn_41")

    _order_id, fields = wait_delivered(harness, workorders, factory)
    assert fields["ref"] == branch
    assert fields["instructions"] == "Do the thing."
    assert fields["repo_url"] == REPO_URL
    assert not gate.exists("ticket_btn_41")


@pytest.mark.redis
def test_a_blank_target_cable_leaves_ref_empty(fake_gh, harness, workorders) -> None:
    """A TARGET cable that names no branch leaves ``ref`` empty, same as no cable."""
    fake_gh.branches = ["dev", "main"]
    fake_gh.default_branch = "main"
    fake_gh.add_issue(41, "queued-ticket", "Do the thing.")
    gate = harness.drop("TicketDispatcher")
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
    harness.pump(2)
    assert "factory picks the branch" in gate.get("status_text")

    factory = attach_factory(harness, gate)
    signal_poll(gate)
    harness.wait_for_widget(gate, "ticket_btn_41")
    gate.click("ticket_btn_41")

    _order_id, fields = wait_delivered(harness, workorders, factory)
    assert fields.get("ref", "") == ""


@pytest.mark.redis
def test_command_mode_delivers_the_issue_text(fake_gh, harness, redis_client, workorders) -> None:
    """Mode 2: title and body leave on COMMAND. The ticket is not claimed."""
    from ticket_dispatcher_app import _LIVE

    gate = _seat(fake_gh, harness)
    assert _click_mux(gate.tag_prefix) == "command"
    sink = _string_sink()
    ok, note = harness.board.connect(
        pin_tag(gate.tag_prefix, "command", "out"),
        pin_tag(sink, "command", "in"),
    )
    assert ok, note
    gate.click("ticket_btn_41")

    assert connected_command(sink) == "queued-ticket\n\nDo the thing."
    assert gate.exists("ticket_btn_41")
    assert workorders() == []
    assert _LIVE[gate.tag_prefix]._sessions.sent == {}
    assert "COMMAND mode" in gate.get("status_text")

    signal_poll(gate)
    harness.wait_until(
        lambda: gate.exists("ticket_btn_41") and "Connected" in gate.get("status_text"),
        message="the unclaimed ticket to stay listed",
    )


@pytest.mark.redis
def test_target_mode_delivers_the_issue_reference(
    fake_gh, harness, redis_client, workorders
) -> None:
    """Mode 3: the issue reference leaves on TARGET. The ticket is not claimed."""
    from ticket_dispatcher_app import _LIVE

    gate = _seat(fake_gh, harness)
    assert _click_mux(gate.tag_prefix) == "command"
    assert _click_mux(gate.tag_prefix) == "target"
    sink = _string_sink()
    ok, note = harness.board.connect(
        pin_tag(gate.tag_prefix, "target", "out"),
        pin_tag(sink, "target", "in"),
    )
    assert ok, note
    gate.click("ticket_btn_41")

    assert connected_target(sink) == "#41"
    assert gate.exists("ticket_btn_41")
    assert workorders() == []
    assert _LIVE[gate.tag_prefix]._sessions.sent == {}
    assert "TARGET mode" in gate.get("status_text")


@pytest.mark.parametrize(
    ("clicks", "mode"),
    [(0, "WORK_ORDER"), (1, "COMMAND"), (2, "TARGET")],
)
def test_a_press_without_repo_is_refused(harness, clicks: int, mode: str) -> None:
    from ticket_dispatcher_app import IssueTicket, _LIVE

    gate = harness.drop("TicketDispatcher")
    for _ in range(clicks):
        _click_mux(gate.tag_prefix)
    harness.pump(1)
    assert gate.get("status_text") == f"{mode} mode · needs REPO"

    _LIVE[gate.tag_prefix]._sync_tickets(
        [IssueTicket(41, "queued-ticket", "Do the thing.", "")]
    )
    harness.pump(1)
    gate.click("ticket_btn_41")

    assert gate.exists("ticket_btn_41")
    assert gate.get("status_text") == f"{mode} mode · needs REPO"


def test_switching_modes_breaks_cables(harness) -> None:
    gate = harness.drop("TicketDispatcher")
    stage = harness.drop("WorkStage")
    ok, note = harness.board.connect(
        pin_tag(gate.tag_prefix, "work_order", "out"),
        pin_tag(stage.tag_prefix, "work_order", "in"),
    )
    assert ok, note
    assert len(harness.board.cables.links) == 1

    assert _click_mux(gate.tag_prefix) == "command"
    harness.pump(1)
    assert harness.board.cables.links == {}
    assert harness.model.connections == []

    refused, refused_note = harness.board.connect(
        pin_tag(gate.tag_prefix, "work_order", "out"),
        pin_tag(stage.tag_prefix, "work_order", "in"),
    )
    assert refused is False
    assert "blocked" in refused_note

    sink = _string_sink()
    ok, note = harness.board.connect(
        pin_tag(gate.tag_prefix, "command", "out"),
        pin_tag(sink, "command", "in"),
    )
    assert ok, note
    assert _click_mux(gate.tag_prefix) == "target"
    harness.pump(1)
    assert harness.board.cables.links == {}


def test_the_selected_mode_persists(harness) -> None:
    from ticket_dispatcher_app import read_parameters

    gate = harness.drop("TicketDispatcher")
    _click_mux(gate.tag_prefix)
    harness.pump(1)
    assert mux_selected(f"{gate.tag_prefix}::mux") == ("command", "command")
    assert read_parameters(gate.tag_prefix)["MUX"] == "command"

    harness.board.save_graph()
    harness.load_graph(harness.model.path)
    restored = harness.driver_for("TicketDispatcher")
    assert mux_selected(f"{restored.tag_prefix}::mux") == ("command", "command")
    assert read_parameters(restored.tag_prefix)["MUX"] == "command"
    assert restored.get("status_text") == "COMMAND mode · needs REPO"
