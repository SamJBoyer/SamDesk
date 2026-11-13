"""Arrow keys pan the board. A trackpad has no middle button."""

from __future__ import annotations

from types import SimpleNamespace

import dearpygui.dearpygui as dpg
import pytest
from samdesk_ui.hit_test import item_state, screen_rect

from samdesk_canvas.board.display_engine import ARROW_PAN_PX_PER_SEC, DisplayEngine
from samdesk_canvas.board.zoom import world_to_display
from samdesk_canvas.panels.status import KEYMAP


def _board(members=None):
    return DisplayEngine(SimpleNamespace(members=members or {}))


def _hold(monkeypatch, keys, *, focused=None, kind="", dragging=False):
    held = set(keys)

    monkeypatch.setattr(dpg, "is_key_down", lambda key: key in held)
    monkeypatch.setattr(dpg, "is_mouse_button_down", lambda _btn: dragging)
    monkeypatch.setattr(dpg, "get_focused_item", lambda: focused)
    monkeypatch.setattr(dpg, "get_item_type", lambda _item: kind)


def test_keymap_names_arrow_pan() -> None:
    assert "arrows pan" in KEYMAP


def test_right_and_down_reveal_that_side(monkeypatch) -> None:
    board = _board()
    _hold(monkeypatch, [dpg.mvKey_Right, dpg.mvKey_Down])

    board._pan_with_arrows(0.25)

    step = ARROW_PAN_PX_PER_SEC * 0.25
    assert board.pan == pytest.approx([-step, -step])


def test_left_and_up_reveal_that_side(monkeypatch) -> None:
    board = _board()
    _hold(monkeypatch, [dpg.mvKey_Left, dpg.mvKey_Up])

    board._pan_with_arrows(0.1)

    step = ARROW_PAN_PX_PER_SEC * 0.1
    assert board.pan == pytest.approx([step, step])


def test_opposite_arrows_cancel(monkeypatch) -> None:
    board = _board()
    _hold(monkeypatch, [dpg.mvKey_Left, dpg.mvKey_Right])

    board._pan_with_arrows(0.2)

    assert board.pan == [0.0, 0.0]


def test_a_focused_input_keeps_the_arrows(monkeypatch) -> None:
    board = _board()
    _hold(monkeypatch, [dpg.mvKey_Left], focused=7, kind="mvAppItemType::mvInputText")

    board._pan_with_arrows(0.2)

    assert board.pan == [0.0, 0.0]


def test_a_left_drag_is_not_also_a_pan(monkeypatch) -> None:
    board = _board()
    _hold(monkeypatch, [dpg.mvKey_Up], dragging=True)

    board._pan_with_arrows(0.2)

    assert board.pan == [0.0, 0.0]


def test_pan_moves_the_node_and_leaves_its_world_position(monkeypatch) -> None:
    member = SimpleNamespace(
        position=[10.0, 20.0],
        hosted_tag=lambda: "node",
        _node_tag="node",
    )
    placed = {"node": [10.0, 20.0]}
    board = _board({"a": member})
    board.zoom = 1.0

    monkeypatch.setattr(dpg, "does_item_exist", lambda tag: tag == "node")
    monkeypatch.setattr(dpg, "set_item_pos", lambda tag, pos: placed.__setitem__(tag, list(pos)))
    monkeypatch.setattr(dpg, "get_item_pos", lambda tag: list(placed[tag]))
    monkeypatch.setattr(dpg, "is_item_active", lambda _tag: False)
    monkeypatch.setattr(dpg, "is_mouse_button_down", lambda _btn: False)

    board.pan_by(-40.0, 15.0)
    board._sync_member_world_position(member)

    assert member.position == [10.0, 20.0]
    assert placed["node"] == world_to_display([10.0, 20.0], 1.0, board.pan)
    assert board.pan == [-40.0, 15.0]


@pytest.mark.canvas
def test_pan_slides_a_hosted_node_and_keeps_its_world_position(harness, monkeypatch) -> None:
    node = harness.drop("GhAccessNode", position=(120, 80))
    member = harness.model.members[node.member_id]
    world = (float(member.position[0]), float(member.position[1]))
    before = [float(v) for v in dpg.get_item_pos(node.tag_prefix)]
    before_screen = screen_rect(item_state(node.tag_prefix))
    assert before_screen is not None

    harness.board.pan_by(-90, 30)
    harness.pump(2)

    after = [float(v) for v in dpg.get_item_pos(node.tag_prefix)]
    after_screen = screen_rect(item_state(node.tag_prefix))
    assert after[0] == pytest.approx(before[0] - 90, abs=1.5)
    assert after[1] == pytest.approx(before[1] + 30, abs=1.5)
    assert after_screen is not None
    assert after_screen[0] == pytest.approx(before_screen[0] - 90, abs=2)
    assert after_screen[1] == pytest.approx(before_screen[1] + 30, abs=2)
    assert member.position[0] == pytest.approx(world[0])
    assert member.position[1] == pytest.approx(world[1])

    monkeypatch.setattr(dpg, "is_key_down", lambda key: key == dpg.mvKey_Right)
    monkeypatch.setattr(dpg, "get_focused_item", lambda: None)
    harness.board._pan_with_arrows(0.25)
    # The next frame must not be another pan, or the step is no longer 0.25s.
    monkeypatch.setattr(dpg, "is_key_down", lambda _key: False)
    harness.pump(1)

    slid = [float(v) for v in dpg.get_item_pos(node.tag_prefix)]
    assert slid[0] == pytest.approx(after[0] - ARROW_PAN_PX_PER_SEC * 0.25, abs=1.5)
    assert member.position[0] == pytest.approx(world[0])
    assert member.position[1] == pytest.approx(world[1])
