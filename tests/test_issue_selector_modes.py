"""Issue Selector output ring: work order, command, and target."""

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


def _cable_when(harness, gate, on_pulse) -> None:
    """Cable WHEN out into an input that records the pulse."""
    from samdesk_canvas.board.samdesk_member import NODE_EDITOR
    from samdesk_ui.cables import add_when_pin

    tag = "samdesk::when-input"
    if not dpg.does_item_exist(tag):
        dpg.add_node(label="when", parent=NODE_EDITOR, tag=tag, pos=(900, 240))
    add_when_pin(tag, role="in", node="Input", caption="")
    dst = pin_tag(tag, "when", "in")
    harness.board.cables.bind_when(dst, on_pulse)
    ok, note = harness.board.connect(pin_tag(gate.tag_prefix, "when", "out"), dst)
    assert ok, note


def _string_input() -> str:
    """A node with COMMAND and TARGET inputs, so a broadcast has somewhere to land."""
    from samdesk_canvas.board.samdesk_member import NODE_EDITOR

    tag = "samdesk::mode-input"
    if not dpg.does_item_exist(tag):
        dpg.add_node(label="input", parent=NODE_EDITOR, tag=tag, pos=(720, 40))
    add_command_pin(tag, role="in", node="Input", caption="")
    add_target_pin(tag, role="in", node="Input", caption="")
    return tag


def _seat(fake_gh, harness):
    """A dispatcher with one labeled issue and its repo cabled."""
    fake_gh.add_issue(41, "queued-ticket", "Do the thing.")
    gate = harness.drop("IssueSelector")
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
    harness.pump(2)
    assert branch in gate.get("status_text")

    factory = attach_factory(harness, gate)
    signal_poll(gate)
    harness.wait_for_widget(gate, "ticket_btn_41")
    gate.click("ticket_btn_41")

    _order_id, fields = wait_delivered(harness, workorders, factory)
    assert fields["ref"] == branch
    assert fields["instructions"] == "Act on #41.\n\nDo the thing."
    assert fields["repo_url"] == REPO_URL
    assert not gate.exists("ticket_btn_41")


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
    from issue_selector_app import _LIVE

    gate = _seat(fake_gh, harness)
    assert _click_mux(gate.tag_prefix) == "command"
    input = _string_input()
    ok, note = harness.board.connect(
        pin_tag(gate.tag_prefix, "command", "out"),
        pin_tag(input, "command", "in"),
    )
    assert ok, note
    gate.click("ticket_btn_41")

    assert connected_command(input)["instructions"] == "queued-ticket\n\nDo the thing."
    assert connected_command(input)["issue"] == "41"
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
    from issue_selector_app import _LIVE

    gate = _seat(fake_gh, harness)
    assert _click_mux(gate.tag_prefix) == "command"
    assert _click_mux(gate.tag_prefix) == "target"
    input = _string_input()
    ok, note = harness.board.connect(
        pin_tag(gate.tag_prefix, "target", "out"),
        pin_tag(input, "target", "in"),
    )
    assert ok, note
    gate.click("ticket_btn_41")

    assert connected_target(input) == {"issue": "41"}
    assert gate.exists("ticket_btn_41")
    assert workorders() == []
    assert _LIVE[gate.tag_prefix]._sessions.sent == {}
    assert "TARGET mode" in gate.get("status_text")


@pytest.mark.parametrize(
    ("clicks", "mode"),
    [(0, "WORK_ORDER"), (1, "COMMAND"), (2, "TARGET")],
)
def test_a_press_without_repo_is_refused(harness, clicks: int, mode: str) -> None:
    from issue_selector_app import IssueTicket, _LIVE

    gate = harness.drop("IssueSelector")
    for _ in range(clicks):
        _click_mux(gate.tag_prefix)
    harness.pump(1)
    assert gate.get("status_text") == f"{mode} mode · needs REPO"

    _LIVE[gate.tag_prefix]._sync_tickets(
        [IssueTicket(41, "queued-ticket", "Do the thing.", "")]
    )
    harness.pump(1)
    pulses: list[str] = []
    _cable_when(harness, gate, lambda: pulses.append("when"))
    gate.click("ticket_btn_41")

    assert gate.exists("ticket_btn_41")
    assert gate.get("status_text") == f"{mode} mode · needs REPO"
    assert pulses == []
    assert harness.board.cables.values.get(pin_tag(gate.tag_prefix, "when", "out"), 0) != 1.0


def test_switching_modes_breaks_cables(harness) -> None:
    gate = harness.drop("IssueSelector")
    stage = harness.drop("TaskStage")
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

    input = _string_input()
    ok, note = harness.board.connect(
        pin_tag(gate.tag_prefix, "command", "out"),
        pin_tag(input, "command", "in"),
    )
    assert ok, note
    assert _click_mux(gate.tag_prefix) == "target"
    harness.pump(1)
    assert harness.board.cables.links == {}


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


@pytest.mark.redis
def test_work_order_mode_fires_when_after_the_order(fake_gh, harness, workorders) -> None:
    """WHEN runs only once the work hash is already published."""
    gate = _seat(fake_gh, harness)
    assert gate.exists("when.in")
    assert gate.exists("when.out")
    factory = attach_factory(harness, gate)
    seen: list[bool] = []

    def on_pulse() -> None:
        rows = [fields for _id, fields in workorders() if fields.get("issue") == "41"]
        seen.append(bool(rows) and rows[0].get("instructions") == "Do the thing.")

    _cable_when(harness, gate, on_pulse)
    # The stage's listener reads the task cable from the last frame's snapshot.
    # A click before that frame leaves the order with no TASK input.
    harness.pump(2)
    gate.click("ticket_btn_41")

    assert seen == [True]
    assert harness.board.cables.values.get(pin_tag(gate.tag_prefix, "when", "out")) == 1.0
    _order_id, fields = wait_delivered(harness, workorders, factory)
    assert fields["instructions"] == "Act on #41.\n\nDo the thing."


@pytest.mark.redis
def test_command_mode_fires_when_after_the_text(fake_gh, harness) -> None:
    """WHEN runs only once the issue text is already on COMMAND."""
    gate = _seat(fake_gh, harness)
    assert _click_mux(gate.tag_prefix) == "command"
    input = _string_input()
    ok, note = harness.board.connect(
        pin_tag(gate.tag_prefix, "command", "out"),
        pin_tag(input, "command", "in"),
    )
    assert ok, note
    seen: list[str | None] = []
    _cable_when(harness, gate, lambda: seen.append(connected_command(input)))
    gate.click("ticket_btn_41")
    assert seen[0]["instructions"] == "queued-ticket\n\nDo the thing."
    assert seen[0]["issue"] == "41"


@pytest.mark.redis
def test_target_mode_fires_when_after_the_reference(fake_gh, harness) -> None:
    """WHEN runs only once the issue reference is already on TARGET."""
    gate = _seat(fake_gh, harness)
    assert _click_mux(gate.tag_prefix) == "command"
    assert _click_mux(gate.tag_prefix) == "target"
    input = _string_input()
    ok, note = harness.board.connect(
        pin_tag(gate.tag_prefix, "target", "out"),
        pin_tag(input, "target", "in"),
    )
    assert ok, note
    seen: list[str | None] = []
    _cable_when(harness, gate, lambda: seen.append(connected_target(input)))
    gate.click("ticket_btn_41")
    assert seen == [{"issue": "41"}]


@pytest.mark.redis
def test_send_tickets_fires_when_after_the_output(fake_gh, harness) -> None:
    """SEND_TICKETS is the row press: a missing id fires nothing, a real one fires WHEN."""
    from issue_selector_app import send_tickets

    gate = _seat(fake_gh, harness)
    assert _click_mux(gate.tag_prefix) == "command"
    input = _string_input()
    ok, note = harness.board.connect(
        pin_tag(gate.tag_prefix, "command", "out"),
        pin_tag(input, "command", "in"),
    )
    assert ok, note
    seen: list[str | None] = []
    _cable_when(harness, gate, lambda: seen.append(connected_command(input)))
    assert send_tickets(gate.tag_prefix, 999) is False
    assert seen == []
    assert send_tickets(gate.tag_prefix, "41") is True
    assert seen[0]["instructions"] == "queued-ticket\n\nDo the thing."
    assert seen[0]["issue"] == "41"
