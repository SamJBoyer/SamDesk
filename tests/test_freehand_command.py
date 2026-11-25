"""Freehand Command: a prompt commits onto COMMAND. Typing does not."""

from __future__ import annotations

import json
from pathlib import Path

import dearpygui.dearpygui as dpg
import pytest
from samdesk_canvas.testing import invoke_callback
from samdesk_contracts.chrome import COMMAND, STATUS_OFF, STATUS_OK, STATUS_WARN, costume_for
from samdesk_ui.cables import add_command_pin, connected_command, pin_tag

from freehand_command_app import WORD_COMMITTED, WORD_EDITED, insert_prompt

pytestmark = pytest.mark.canvas

PROMPT = "fix the gate\nkeep the tests"


def _input() -> str:
    """A COMMAND input, so a broadcast has somewhere to land."""
    from samdesk_canvas.board.samdesk_member import NODE_EDITOR

    tag = "samdesk::freehand-input"
    if not dpg.does_item_exist(tag):
        dpg.add_node(label="input", parent=NODE_EDITOR, tag=tag, pos=(720, 40))
    add_command_pin(tag, role="in", node="Input", caption="")
    return tag


def _seat(harness, output) -> str:
    input = _input()
    ok, note = harness.board.connect(
        pin_tag(output.tag_prefix, "command", "out"),
        pin_tag(input, "command", "in"),
    )
    assert ok, note
    return input


def _commit_key(node, monkeypatch: pytest.MonkeyPatch, *, ctrl: bool) -> None:
    """Fire the node's Enter handler with the box hot, ctrl held or not."""
    hot = node.tag("prompt")

    def down(key) -> bool:
        return bool(ctrl) and key == dpg.mvKey_LControl

    monkeypatch.setattr(dpg, "is_key_down", down)
    monkeypatch.setattr(dpg, "is_item_focused", lambda item: item == hot)
    monkeypatch.setattr(dpg, "is_item_active", lambda item: item == hot)
    callback = dpg.get_item_callback(node.tag("commit_key"))
    assert callback is not None
    invoke_callback(callback, node.tag("commit_key"), dpg.mvKey_Return, None)


def _fill(node) -> tuple[int, ...]:
    color = node.user_data("lamp") or ()
    return tuple(int(channel) for channel in color)


def test_costume_reads_as_a_command_output() -> None:
    costume = costume_for("FreehandCommand")
    assert costume.title.strip() == "FREEHAND COMMAND"
    assert "command" in costume.caption
    assert costume.title_color[:3] != COMMAND[:3]
    assert costume.hover_color[:3] != COMMAND[:3]


def test_node_is_a_command_output_with_one_prompt(harness) -> None:
    from samdesk_canvas.board.samdesk_registry import all_fe_specs

    specs = {spec.name: spec for spec in all_fe_specs()}
    spec = specs["FreehandCommand"]
    assert spec.native_graph is True
    assert spec.backends == ()
    assert spec.parameters == ("PROMPT",)
    assert [(pin.name, pin.kind, pin.role) for pin in spec.pins] == [
        ("command", "command", "out")
    ]

    node = harness.drop("FreehandCommand")
    assert node.exists("prompt")
    assert node.exists("mark")
    assert node.exists("lamp")
    assert node.exists("command.out")
    assert not node.exists("command.in")
    assert node.get("prompt") == ""
    assert node.get("mark") == WORD_COMMITTED
    assert node.shown("mark") is False
    assert _fill(node)[:3] == STATUS_OFF[:3]


def test_typing_does_not_broadcast_and_ctrl_enter_does(harness, monkeypatch) -> None:
    node = harness.drop("FreehandCommand")
    input = _seat(harness, node)
    assert insert_prompt(node.tag_prefix, "alpha") is True
    assert connected_command(input) == "alpha"
    assert node.get("mark") == WORD_COMMITTED
    assert _fill(node)[:3] == STATUS_OK[:3]

    node.set("prompt", "alpha\nstill typing")
    node.fire("prompt")
    harness.pump(2)
    assert connected_command(input) == "alpha"
    assert node.get("mark") == WORD_EDITED
    assert _fill(node)[:3] == STATUS_WARN[:3]

    _commit_key(node, monkeypatch, ctrl=False)
    harness.pump(1)
    assert connected_command(input) == "alpha"
    assert node.get("mark") == WORD_EDITED

    _commit_key(node, monkeypatch, ctrl=True)
    assert connected_command(input) == "alpha\nstill typing"
    assert node.get("prompt") == "alpha\nstill typing"
    assert node.get("mark") == WORD_COMMITTED
    assert _fill(node)[:3] == STATUS_OK[:3]


def test_insert_prompt_commits_and_misses_an_unhosted_tag(harness) -> None:
    node = harness.drop("FreehandCommand")
    input = _seat(harness, node)
    node.set("prompt", "draft")
    harness.pump(1)
    assert connected_command(input) == ""

    assert insert_prompt(node.tag_prefix, PROMPT) is True
    assert node.get("prompt") == PROMPT
    assert node.get("mark") == WORD_COMMITTED
    assert connected_command(input) == PROMPT
    assert insert_prompt("samdesk::not-hosted", "nope") is False
    assert connected_command(input) == PROMPT


def test_prompt_persists_across_save_and_load(harness, tmp_path: Path) -> None:
    from samdesk_canvas.panels.file_explorer import SAVE_TAG

    node = harness.drop("FreehandCommand")
    assert insert_prompt(node.tag_prefix, PROMPT) is True
    node.set("prompt", "uncommitted draft")
    harness.pump(1)

    callback = dpg.get_item_callback(SAVE_TAG)
    assert callback is not None
    invoke_callback(callback, SAVE_TAG, None, None)

    saved = json.loads((tmp_path / "graph.json").read_text(encoding="utf-8"))
    assert saved["members"][node.member_id]["parameters"]["PROMPT"] == PROMPT

    harness.load_graph(tmp_path / "graph.json")
    again = harness.driver_for("FreehandCommand")
    assert again.get("prompt") == PROMPT
    assert again.get("mark") == WORD_COMMITTED
    input = _seat(harness, again)
    assert connected_command(input) == PROMPT
