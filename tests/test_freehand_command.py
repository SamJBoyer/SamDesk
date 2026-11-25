"""Freehand Command: the box is the COMMAND. Typing updates it."""

from __future__ import annotations

import json
from pathlib import Path

import dearpygui.dearpygui as dpg
import pytest
from samdesk_canvas.testing import invoke_callback
from samdesk_contracts.chrome import COMMAND, costume_for
from samdesk_ui.cables import add_command_pin, connected_command, pin_tag

from freehand_command_app import insert_prompt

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


def _command(text: str) -> dict[str, str]:
    body = str(text or "").strip()
    title = next((line.strip() for line in body.splitlines() if line.strip()), "")
    payload = {"instructions": body} if body else {}
    if title:
        payload["title"] = title
    return payload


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
    assert node.exists("command.out")
    assert not node.exists("command.in")
    assert not node.exists("mark")
    assert not node.exists("lamp")
    assert node.get("prompt") == ""


def test_typing_updates_the_command(harness) -> None:
    node = harness.drop("FreehandCommand")
    input = _seat(harness, node)
    assert insert_prompt(node.tag_prefix, "alpha") is True
    assert connected_command(input) == _command("alpha")

    node.set("prompt", "alpha\nstill typing")
    node.fire("prompt")
    harness.pump(1)
    assert connected_command(input) == _command("alpha\nstill typing")
    assert node.get("prompt") == "alpha\nstill typing"


def test_insert_prompt_replaces_the_box_and_misses_an_unhosted_tag(harness) -> None:
    node = harness.drop("FreehandCommand")
    input = _seat(harness, node)
    node.set("prompt", "draft")
    node.fire("prompt")
    assert connected_command(input) == _command("draft")

    assert insert_prompt(node.tag_prefix, PROMPT) is True
    assert node.get("prompt") == PROMPT
    assert connected_command(input) == _command(PROMPT)
    assert insert_prompt("samdesk::not-hosted", "nope") is False
    assert connected_command(input) == _command(PROMPT)


def test_prompt_persists_across_save_and_load(harness, tmp_path: Path) -> None:
    from samdesk_canvas.panels.file_explorer import SAVE_TAG

    node = harness.drop("FreehandCommand")
    assert insert_prompt(node.tag_prefix, PROMPT) is True
    node.set("prompt", "uncommitted draft")
    node.fire("prompt")
    harness.pump(1)

    callback = dpg.get_item_callback(SAVE_TAG)
    assert callback is not None
    invoke_callback(callback, SAVE_TAG, None, None)

    saved = json.loads((tmp_path / "graph.json").read_text(encoding="utf-8"))
    assert saved["members"][node.member_id]["parameters"]["PROMPT"] == "uncommitted draft"

    harness.load_graph(tmp_path / "graph.json")
    again = harness.driver_for("FreehandCommand")
    assert again.get("prompt") == "uncommitted draft"
    input = _seat(harness, again)
    assert connected_command(input) == _command("uncommitted draft")
