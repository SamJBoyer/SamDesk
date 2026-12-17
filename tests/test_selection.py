"""Drag selection selects every node in the box and the cables on those nodes."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from samdesk_ui.cables import pin_tag
from samdesk_ui.hit_test import item_state, screen_rect

pytestmark = pytest.mark.canvas


def _selected_aliases(editor: str) -> set[str]:
    found: set[str] = set()
    for raw in dpg.get_selected_nodes(editor) or []:
        try:
            alias = dpg.get_item_alias(raw)
        except Exception:
            alias = None
        if alias:
            found.add(str(alias))
    return found


def _link_ends(editor: str) -> set[str]:
    ends: set[str] = set()
    for link in dpg.get_selected_links(editor) or []:
        cfg = dpg.get_item_configuration(link) or {}
        for key in ("attr_1", "attr_2"):
            if cfg.get(key):
                ends.add(str(cfg[key]))
    return ends


def test_drag_box_selects_covered_nodes_and_their_cables(harness) -> None:
    from samdesk_canvas.board.display_engine import NODE_EDITOR

    git = harness.drop("GhAccessNode", position=(40, 40))
    near = harness.drop("IssueSelector", position=(460, 40))
    far = harness.drop("MergeResolver", position=(40, 920))
    harness.board.on_link(
        NODE_EDITOR,
        (
            pin_tag(git.tag_prefix, "repo", "out"),
            pin_tag(near.tag_prefix, "repo", "in"),
        ),
    )
    harness.board.on_link(
        NODE_EDITOR,
        (
            pin_tag(git.tag_prefix, "repo", "out"),
            pin_tag(far.tag_prefix, "repo", "in"),
        ),
    )
    harness.settle()  # cables are design commands

    git_rect = screen_rect(item_state(git.tag_prefix))
    near_rect = screen_rect(item_state(near.tag_prefix))
    far_rect = screen_rect(item_state(far.tag_prefix))
    assert git_rect and near_rect and far_rect
    box_a = (min(git_rect[0], near_rect[0]) - 12, min(git_rect[1], near_rect[1]) - 12)
    box_b = (max(git_rect[2], near_rect[2]) + 12, max(git_rect[3], near_rect[3]) + 12)
    assert far_rect[1] > box_b[1]

    harness.board.select_in_rect(box_a, box_b)
    harness.pump(2)

    selected = _selected_aliases(NODE_EDITOR)
    assert git.tag_prefix in selected
    assert near.tag_prefix in selected
    assert far.tag_prefix not in selected

    ends = _link_ends(NODE_EDITOR)
    assert pin_tag(near.tag_prefix, "repo", "in") in ends
    assert pin_tag(far.tag_prefix, "repo", "in") in ends
    assert not dpg.does_item_exist(f"{git.tag_prefix}::close")

    harness.screenshot("selection")

    harness.board.on_key_press(None, dpg.mvKey_Delete)
    harness.settle()  # the delete is a design command
    assert git.member_id not in harness.model.members
    assert near.member_id not in harness.model.members
    assert far.member_id in harness.model.members
    assert not harness.board.cables.links


def test_backspace_deletes_a_selected_node_but_not_while_typing(harness, monkeypatch) -> None:
    git = harness.drop("GhAccessNode", position=(40, 40))
    field = dpg.get_alias_id(git.tag("git_url"))
    harness.board.select_member(git.member_id)
    harness.pump(1)

    monkeypatch.setattr(dpg, "get_focused_item", lambda: field)
    harness.board.on_key_press(None, dpg.mvKey_Back)
    harness.board.on_key_press(None, dpg.mvKey_Delete)
    harness.pump(1)
    assert git.member_id in harness.model.members

    monkeypatch.setattr(dpg, "get_focused_item", lambda: None)
    harness.board.on_key_press(None, dpg.mvKey_Back)
    harness.pump(2)
    assert git.member_id not in harness.model.members
