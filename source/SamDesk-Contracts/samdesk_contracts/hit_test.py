"""Pointer hit tests against laid-out Dear PyGui items, in viewport pixels."""

from __future__ import annotations

from typing import Optional

import dearpygui.dearpygui as dpg

Pointer = tuple[float, float]
Rect = tuple[float, float, float, float]


def item_children(tag) -> list:
    """Children in every slot. Missing items have none."""
    try:
        if not dpg.does_item_exist(tag):
            return []
        children = dpg.get_item_children(tag)
    except Exception:
        return []
    if not children:
        return []
    if isinstance(children, dict):
        kids = []
        for slot_kids in children.values():
            if slot_kids:
                kids.extend(list(slot_kids))
        return kids
    return list(children)


def item_state(tag) -> dict:
    if not dpg.does_item_exist(tag):
        return {}
    try:
        return dpg.get_item_state(tag) or {}
    except Exception:
        return {}


def is_hovered(tag) -> bool:
    return bool(item_state(tag).get("hovered"))


def screen_rect(state: dict) -> Optional[Rect]:
    """Viewport rect from item state, or None when it is not laid out.

    Nodes publish ``rect_min`` / ``rect_max``. Child windows (the side
    panes) publish ``pos`` + ``rect_size`` instead. A zero rect, which the
    node editor reports, is ignored so ``pos`` cannot be read as screen
    space — for a node that field is the editor grid.
    """
    rect_min = state.get("rect_min")
    rect_max = state.get("rect_max")
    if rect_min is not None or rect_max is not None:
        if not rect_min or not rect_max or len(rect_min) < 2 or len(rect_max) < 2:
            return None
        left, top = float(rect_min[0]), float(rect_min[1])
        right, bottom = float(rect_max[0]), float(rect_max[1])
        if right <= left or bottom <= top:
            return None
        return left, top, right, bottom
    pos = state.get("pos")
    size = state.get("rect_size")
    if not pos or not size or len(pos) < 2 or len(size) < 2:
        return None
    left, top = float(pos[0]), float(pos[1])
    right = left + float(size[0])
    bottom = top + float(size[1])
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def pointer_inside(tag, pointer: Pointer) -> bool:
    """True when ``pointer`` sits inside ``tag``'s laid-out screen rect."""
    if not tag or not dpg.does_item_exist(tag):
        return False
    try:
        if not dpg.is_item_shown(tag):
            return False
    except Exception:
        pass
    rect = screen_rect(item_state(tag))
    if rect is None:
        return False
    left, top, right, bottom = rect
    x, y = pointer
    return left <= x <= right and top <= y <= bottom


def subtree_hovered(tag, seen: Optional[set] = None) -> bool:
    """True when ``tag`` or any descendant is the hovered widget.

    Hover lands on the innermost widget (a log, a list), not on the pane or
    node that owns it.
    """
    if not tag:
        return False
    seen = seen if seen is not None else set()
    key = str(tag)
    if key in seen:
        return False
    seen.add(key)
    if is_hovered(tag):
        return True
    for child in item_children(tag):
        if subtree_hovered(child, seen):
            return True
    return False


def pointer_over(tag, pointer: Pointer) -> bool:
    """Pointer inside ``tag``'s rect, or on any widget in its subtree."""
    return pointer_inside(tag, pointer) or subtree_hovered(tag)
