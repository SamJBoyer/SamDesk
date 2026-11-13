"""Scroll boxes that keep the mouse wheel off the canvas.

A Dear PyGui combo draws its list as an ImGui popup. That popup is not a
child of the node or the panel that owns the combo, and while it is open the
combo's own rect collapses to a zero-height line along the button's bottom
edge. The canvas hit test walks widget trees, misses the popup, and zooms.
The graph bar used to measure only its own combo. The next combo — the model
catalog — brought the zoom back.

``layout.combo`` and ``layout.list_well`` register here. The canvas asks
:func:`claims_wheel` before it zooms. A list well is a child window and
usually sits inside a node; registering it means a well that is not in that
tree still keeps the wheel.
"""

from __future__ import annotations

from typing import Optional

from samdesk_contracts import hit_test

# ImGui CalcMaxPopupHeightFromItemCount on the global theme: font 16,
# ItemSpacing.y 5, WindowPadding.y 8. The graph bar's open list is this
# number; node zoom does not restyle that popup.
_FONT = 16.0
_SPACING = 5.0
_PAD = 8.0

_ROWS_SMALL = 4
_ROWS_REGULAR = 8
_ROWS_LARGE = 20

Rect = tuple[float, float, float, float]

# tag -> row cap used when the widget does not report a height mode.
_COMBOS: dict[str, int] = {}
_WELLS: set[str] = set()


def popup_height(rows: int) -> float:
    """Pixel height of an open combo list that shows ``rows`` rows."""
    count = int(rows)
    if count <= 0:
        return 0.0
    return (_FONT + _SPACING) * count - _SPACING + _PAD * 2


def register_combo(tag: str, *, max_rows: int = _ROWS_REGULAR) -> None:
    """Remember a combo whose open list must keep the wheel."""
    _COMBOS[str(tag)] = max(1, int(max_rows))


def register_well(tag: str) -> None:
    """Remember a list well whose hover must keep the wheel."""
    _WELLS.add(str(tag))


def forget_prefix(prefix: str) -> None:
    """Drop scroll boxes owned by a deleted node."""
    text = str(prefix or "")
    if not text:
        return
    head = text if text.endswith("::") else f"{text}::"

    def owned(tag: str) -> bool:
        return tag == text or tag.startswith(head)

    for tag in [item for item in _COMBOS if owned(item)]:
        _COMBOS.pop(tag, None)
    for tag in [item for item in _WELLS if owned(item)]:
        _WELLS.discard(tag)


def rows_for_height_mode(mode: object) -> int:
    """Visible-row cap for a Dear PyGui ``height_mode`` value.

    ``None`` and regular are 8, small is 4, large and largest are 20.
    Largest shrinks to the item count in :func:`combo_popup_rect`.
    """
    import dearpygui.dearpygui as dpg

    if mode is None or mode == getattr(dpg, "mvComboHeight_Regular", 1):
        return _ROWS_REGULAR
    if mode == getattr(dpg, "mvComboHeight_Small", 0):
        return _ROWS_SMALL
    if mode == getattr(dpg, "mvComboHeight_Large", 2):
        return _ROWS_LARGE
    if mode == getattr(dpg, "mvComboHeight_Largest", 3):
        return _ROWS_LARGE
    return _ROWS_REGULAR


def combo_popup_rect(tag: str, *, max_rows: Optional[int] = None) -> Optional[Rect]:
    """Viewport rect of an open combo list, or None when it is closed.

    ``max_rows`` forces the cap (the graph bar's small list is 4). Otherwise
    the live ``height_mode`` wins, then the cap from :func:`register_combo`.
    """
    import dearpygui.dearpygui as dpg

    if not tag or not dpg.does_item_exist(tag):
        return None
    try:
        state = dpg.get_item_state(tag) or {}
    except Exception:
        return None
    rect_min = state.get("rect_min")
    rect_max = state.get("rect_max")
    if not rect_min or not rect_max or len(rect_min) < 2 or len(rect_max) < 2:
        return None
    left, top = float(rect_min[0]), float(rect_min[1])
    right, bottom = float(rect_max[0]), float(rect_max[1])
    # Closed: the combo is a normal button. Open: the rect is a line.
    if right <= left or bottom - top > 0.5:
        return None
    cap = max_rows if max_rows is not None else _live_cap(tag)
    if cap is None:
        cap = _COMBOS.get(str(tag), _ROWS_REGULAR)
    rows = _visible_rows(tag, cap)
    if rows <= 0:
        return None
    return left, top, right, top + popup_height(rows)


def claims_wheel(pointer) -> bool:
    """True when ``pointer`` is over a registered scroll box.

    An open combo claims the rectangle under its button. A list well claims
    its hover, including a well that is not a child of a hosted node.
    """
    try:
        x = float(pointer[0])
        y = float(pointer[1])
    except (TypeError, ValueError, IndexError):
        return False
    point = (x, y)
    for tag in list(_COMBOS):
        try:
            rect = combo_popup_rect(tag)
        except Exception:
            continue
        if rect is None:
            continue
        left, top, right, bottom = rect
        if left <= x <= right and top <= y <= bottom:
            return True
    for tag in list(_WELLS):
        try:
            if hit_test.pointer_over(tag, point):
                return True
        except Exception:
            continue
    return False


def _live_cap(tag: str) -> Optional[int]:
    import dearpygui.dearpygui as dpg

    try:
        cfg = dpg.get_item_configuration(tag) or {}
    except Exception:
        return None
    if "height_mode" not in cfg:
        return None
    mode = cfg.get("height_mode")
    if mode == getattr(dpg, "mvComboHeight_Largest", 3):
        items = cfg.get("items")
        if isinstance(items, (list, tuple)) and items:
            return len(items)
        return _ROWS_LARGE
    return rows_for_height_mode(mode)


def _visible_rows(tag: str, cap: int) -> int:
    import dearpygui.dearpygui as dpg

    try:
        cfg = dpg.get_item_configuration(tag) or {}
    except Exception:
        return max(0, int(cap))
    items = cfg.get("items")
    if not isinstance(items, (list, tuple)):
        return max(0, int(cap))
    return max(0, min(len(items), int(cap)))
