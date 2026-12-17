"""Freehand Command view: a prompt commits onto COMMAND. Typing does not.

The model's commit logic is headless in ``test_simple_source_models``
(``test_freehand_command_commits_onto_command``). These canvas tests keep the
view: the box, the mark and the lamp, Ctrl+Enter, the public call, and save.
What the pin carries is read from the runner's published outputs, which the
viewer mirrors onto the board's cables.
"""

from __future__ import annotations

import json

import dearpygui.dearpygui as dpg
import pytest
from samdesk_canvas.testing import invoke_callback
from samdesk_contracts.chrome import COMMAND, STATUS_OFF, STATUS_OK, STATUS_WARN, costume_for
from samdesk_ui.cables import pin_tag

from freehand_command_app import WORD_COMMITTED, WORD_EDITED, insert_prompt

PROMPT = "fix the gate\nkeep the tests"


def _sent(harness, node):
    """What the COMMAND pin carries, as the runner published it."""
    return harness.board.cables.values.get(pin_tag(node.tag_prefix, "command", "out"))


def _wait_committed(harness, node, text: str) -> None:
    """Wait until the runner published ``text`` on the pin and the view drew it as committed."""
    harness.settle()
    harness.wait_until(
        lambda: _sent(harness, node) == text and node.get("mark") == WORD_COMMITTED,
        message=f"{text!r} committed on the command pin",
    )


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


@pytest.mark.canvas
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


@pytest.mark.canvas
def test_typing_does_not_broadcast_and_ctrl_enter_does(harness, monkeypatch) -> None:
    node = harness.drop("FreehandCommand")
    assert insert_prompt(node.tag_prefix, "alpha") is True
    _wait_committed(harness, node, "alpha")
    assert _fill(node)[:3] == STATUS_OK[:3]

    node.set("prompt", "alpha\nstill typing")
    node.fire("prompt")
    harness.pump(2)
    harness.settle()
    assert _sent(harness, node) == "alpha"
    assert node.get("mark") == WORD_EDITED
    assert _fill(node)[:3] == STATUS_WARN[:3]

    _commit_key(node, monkeypatch, ctrl=False)
    harness.pump(1)
    harness.settle()
    assert _sent(harness, node) == "alpha"
    assert node.get("mark") == WORD_EDITED

    _commit_key(node, monkeypatch, ctrl=True)
    _wait_committed(harness, node, "alpha\nstill typing")
    assert node.get("prompt") == "alpha\nstill typing"
    assert _fill(node)[:3] == STATUS_OK[:3]


@pytest.mark.canvas
def test_insert_prompt_commits_and_misses_an_unhosted_tag(harness) -> None:
    node = harness.drop("FreehandCommand")
    node.set("prompt", "draft")
    harness.pump(1)
    harness.settle()
    assert _sent(harness, node) == ""

    assert insert_prompt(node.tag_prefix, PROMPT) is True
    _wait_committed(harness, node, PROMPT)
    assert node.get("prompt") == PROMPT
    assert insert_prompt("samdesk::not-hosted", "nope") is False
    harness.settle()
    assert _sent(harness, node) == PROMPT


@pytest.mark.canvas
def test_the_committed_prompt_is_saved_not_the_draft(harness) -> None:
    """Graph > Save writes the committed prompt. Reopening it is the model's
    ``PROMPT`` parameter (``test_freehand_command_commits_onto_command``)."""
    from samdesk_canvas.panels.file_explorer import SAVE_TAG

    node = harness.drop("FreehandCommand")
    assert insert_prompt(node.tag_prefix, PROMPT) is True
    _wait_committed(harness, node, PROMPT)
    node.set("prompt", "uncommitted draft")
    harness.pump(1)

    callback = dpg.get_item_callback(SAVE_TAG)
    assert callback is not None
    invoke_callback(callback, SAVE_TAG, None, None)
    harness.settle()

    saved = json.loads(harness.graph_path.read_text(encoding="utf-8"))
    assert saved["members"][node.member_id]["parameters"]["PROMPT"] == PROMPT
