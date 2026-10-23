"""Drag selection selects every node in the box and the cables on those nodes."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from samdesk_contracts.cables import pin_tag
from samdesk_contracts.hit_test import item_state, screen_rect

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
    from engine.display_engine import NODE_EDITOR

    git = harness.drop("git", position=(40, 40))
    near = harness.drop("work_dispatcher", position=(460, 40))
    far = harness.drop("merge_manager", position=(40, 920))
    harness.board.on_link(
        NODE_EDITOR,
        (
            pin_tag(git.tag_prefix, "git", "out"),
            pin_tag(near.tag_prefix, "git", "in"),
        ),
    )
    harness.board.on_link(
        NODE_EDITOR,
        (
            pin_tag(git.tag_prefix, "git", "out"),
            pin_tag(far.tag_prefix, "git", "in"),
        ),
    )
    harness.pump(2)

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
    assert pin_tag(near.tag_prefix, "git", "in") in ends
    assert pin_tag(far.tag_prefix, "git", "in") in ends
    assert not dpg.does_item_exist(f"{git.tag_prefix}::close")

    harness.screenshot("selection")

    harness.board.on_key_press(None, dpg.mvKey_Delete)
    harness.pump(2)
    assert git.member_id not in harness.model.members
    assert near.member_id not in harness.model.members
    assert far.member_id in harness.model.members
    assert not harness.board.cables.links


def test_backspace_deletes_a_selected_node_but_not_while_typing(harness, monkeypatch) -> None:
    git = harness.drop("git", position=(40, 40))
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


def test_delete_twice_in_a_grouped_text_field_keeps_the_node(harness) -> None:
    """Model search and the git url field both sit in groups.

    Dear PyGui names the group, not the input. Two Deletes must edit that
    field and leave the selected node on the board.
    """
    git = harness.drop("git", position=(40, 40))
    model = harness.drop("model", position=(40, 280))
    for node, suffix in ((git, "git_url"), (model, "search")):
        harness.board.select_member(node.member_id)
        field = node.tag(suffix)
        dpg.set_value(field, "composer")
        dpg.focus_item(field)
        harness.pump(3)
        harness.board.on_key_press(None, dpg.mvKey_Delete)
        harness.board.on_key_press(None, dpg.mvKey_Delete)
        harness.pump(1)
        assert node.member_id in harness.model.members
        assert dpg.does_item_exist(field)
