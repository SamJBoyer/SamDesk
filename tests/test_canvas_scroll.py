"""Wheel zoom runs only when the pointer is on empty canvas."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from engine.display_engine import (
    BOTTOM_BAR_TAG,
    EDITOR_HOST_TAG,
    GRAPH_SELECT_TAG,
    NODE_EDITOR,
    SIDEBAR_TAG,
    SUPERVISOR_PANEL_TAG,
    DisplayEngine,
)


def _engine(monkeypatch, *, rects, mouse, hovered=(), children=None, pos_size=(), items=None):
    import engine.display_engine as de

    hovered = set(hovered)
    children = children or {}
    pos_size = set(pos_size)
    if items is None:
        items = ["a", "b", "c", "d"]

    def exists(tag):
        return tag in rects or tag in hovered or tag in children

    def state(tag):
        payload = {"hovered": tag in hovered}
        if tag not in rects:
            return payload
        (x0, y0), (x1, y1) = rects[tag]
        if tag in pos_size:
            # Child windows publish pos + rect_size, not rect_min / rect_max.
            payload["pos"] = [x0, y0]
            payload["rect_size"] = [x1 - x0, y1 - y0]
        else:
            payload["rect_min"] = [x0, y0]
            payload["rect_max"] = [x1, y1]
        return payload

    monkeypatch.setattr(de.dpg, "does_item_exist", exists)
    monkeypatch.setattr(de.dpg, "is_item_shown", lambda tag: True)
    monkeypatch.setattr(de.dpg, "get_mouse_pos", lambda local=False: list(mouse))
    monkeypatch.setattr(de.dpg, "get_item_state", state)
    monkeypatch.setattr(
        de.dpg,
        "get_item_children",
        lambda tag, slot=None: children.get(tag, []),
    )
    monkeypatch.setattr(
        de.dpg,
        "get_item_configuration",
        lambda tag: {"items": list(items)} if tag == GRAPH_SELECT_TAG else {},
    )

    engine = DisplayEngine(SimpleNamespace(members={}))
    engine._pointer = [float(mouse[0]), float(mouse[1])]
    engine.zoom_by = MagicMock()
    engine._clamp_scroll = MagicMock()
    return engine


def _place_editor(rects):
    rects[NODE_EDITOR] = ([200, 40], [900, 700])
    rects[EDITOR_HOST_TAG] = ([200, 40], [900, 700])
    rects[SIDEBAR_TAG] = ([0, 40], [196, 700])
    rects[SUPERVISOR_PANEL_TAG] = ([908, 40], [1200, 700])
    rects["graph_bar"] = ([0, 0], [1200, 36])
    rects[BOTTOM_BAR_TAG] = ([0, 708], [1200, 740])


def test_zero_editor_rect_uses_hover_not_grid_pos(monkeypatch):
    """The node editor's pos is not screen space, and its rect is 0×0."""
    import engine.display_engine as de

    rects = {
        NODE_EDITOR: ([0, 0], [1, 1]),
        EDITOR_HOST_TAG: ([200, 40], [900, 540]),
    }
    engine = _engine(monkeypatch, rects=rects, mouse=(40, 200))

    def state(tag, editor_hovered=False):
        if tag == NODE_EDITOR:
            return {
                "hovered": editor_hovered,
                "rect_min": [0, 0],
                "rect_max": [0, 0],
                "pos": [0, 0],
                "rect_size": [800, 600],
            }
        if tag == EDITOR_HOST_TAG:
            return {"hovered": False, "pos": [200, 40], "rect_size": [700, 500]}
        return {"hovered": False}

    monkeypatch.setattr(de.dpg, "get_item_state", lambda tag: state(tag))
    engine.on_wheel(None, 1)
    engine.zoom_by.assert_not_called()

    monkeypatch.setattr(
        de.dpg, "get_item_state", lambda tag: state(tag, editor_hovered=True)
    )
    engine.on_wheel(None, 1)
    engine.zoom_by.assert_called_once_with(1.0)


def test_wheel_does_not_zoom_off_the_canvas(monkeypatch):
    rects = {}
    _place_editor(rects)
    engine = _engine(monkeypatch, rects=rects, mouse=(-10, -10))

    engine.on_wheel(None, 1)

    engine.zoom_by.assert_not_called()


def test_wheel_zooms_on_empty_canvas(monkeypatch):
    rects = {}
    _place_editor(rects)
    engine = _engine(monkeypatch, rects=rects, mouse=(400, 300))

    engine.on_wheel(None, 1)

    engine.zoom_by.assert_called_once_with(1.0)
    engine._clamp_scroll.assert_called_once()


def test_wheel_does_not_zoom_over_a_node(monkeypatch):
    """The node editor stays hovered while the pointer is over a hosted node."""
    rects = {}
    _place_editor(rects)
    rects["node-a"] = ([350, 250], [550, 450])
    engine = _engine(
        monkeypatch,
        rects=rects,
        mouse=(400, 300),
        hovered={NODE_EDITOR, "node-a"},
    )
    engine.model.members = {"a": SimpleNamespace(hosted_tag=lambda: "node-a")}

    engine.on_wheel(None, -1)

    engine.zoom_by.assert_not_called()


def test_wheel_does_not_zoom_over_a_node_child(monkeypatch):
    """A log inside a node hovers the inner widget, not the node editor."""
    rects = {}
    _place_editor(rects)
    rects["node-a"] = ([350, 250], [550, 450])
    engine = _engine(
        monkeypatch,
        rects=rects,
        mouse=(400, 300),
        hovered={"node-a::log"},
        children={"node-a": {"1": ["node-a::log"]}},
    )
    engine.model.members = {"a": SimpleNamespace(hosted_tag=lambda: "node-a")}
    # Cursor is on the log. Even if the node rect were missing, the child hover
    # must keep the wheel off the canvas. Drop the node rect to force that path.
    del rects["node-a"]

    assert engine._canvas_hovered() is False
    engine.on_wheel(None, 1)
    engine.zoom_by.assert_not_called()


def test_wheel_does_not_zoom_over_side_panes(monkeypatch):
    rects = {}
    _place_editor(rects)
    engine = _engine(
        monkeypatch,
        rects=rects,
        mouse=(40, 200),
        pos_size=(SIDEBAR_TAG, SUPERVISOR_PANEL_TAG, "graph_bar", BOTTOM_BAR_TAG),
    )

    engine.on_wheel(None, 1)
    engine.zoom_by.assert_not_called()

    engine._pointer = [1000.0, 200.0]
    engine.on_wheel(None, 1)
    engine.zoom_by.assert_not_called()


def test_wheel_does_not_zoom_over_a_side_pane_child(monkeypatch):
    """Supervisor logs hover the inner text, not the pane window."""
    rects = {}
    _place_editor(rects)
    # Pointer sits where the editor rect is, and the pane rect is missing, so
    # only the hovered log descendant can keep the wheel off the canvas.
    del rects[SUPERVISOR_PANEL_TAG]
    engine = _engine(
        monkeypatch,
        rects=rects,
        mouse=(400, 300),
        hovered={NODE_EDITOR, f"{SUPERVISOR_PANEL_TAG}::process_log"},
        children={
            SUPERVISOR_PANEL_TAG: {
                "1": [f"{SUPERVISOR_PANEL_TAG}::body"],
            },
            f"{SUPERVISOR_PANEL_TAG}::body": {
                "1": [f"{SUPERVISOR_PANEL_TAG}::process_log"],
            },
        },
    )

    assert engine._canvas_hovered() is False
    engine.on_wheel(None, 1)
    engine.zoom_by.assert_not_called()


def test_wheel_does_not_zoom_over_the_open_graph_list(monkeypatch):
    """The graph dropdown hangs over the canvas and is not a child of the bar."""
    rects = {}
    _place_editor(rects)
    rects[GRAPH_SELECT_TAG] = ([220, 36], [352, 36])
    engine = _engine(monkeypatch, rects=rects, mouse=(260, 80))

    popup = engine._graph_select_popup_rect()
    assert popup is not None
    left, top, right, bottom = popup
    assert left <= 260 <= right and top <= 80 <= bottom

    engine.on_wheel(None, 1)
    engine.zoom_by.assert_not_called()


def test_wheel_zooms_beside_an_open_graph_list(monkeypatch):
    rects = {}
    _place_editor(rects)
    rects[GRAPH_SELECT_TAG] = ([220, 36], [352, 36])
    engine = _engine(monkeypatch, rects=rects, mouse=(500, 80))

    engine.on_wheel(None, 1)
    engine.zoom_by.assert_called_once_with(1.0)


def test_short_graph_list_leaves_the_canvas_below_it(monkeypatch):
    """Fewer than four graphs means a shorter popup."""
    rects = {}
    _place_editor(rects)
    rects[GRAPH_SELECT_TAG] = ([220, 36], [352, 36])
    engine = _engine(monkeypatch, rects=rects, mouse=(260, 50), items=["only"])

    popup = engine._graph_select_popup_rect()
    assert popup is not None
    assert popup[3] - popup[1] == 32

    engine.on_wheel(None, 1)
    engine.zoom_by.assert_not_called()

    engine._pointer = [260.0, 80.0]
    engine.on_wheel(None, 1)
    engine.zoom_by.assert_called_once_with(1.0)


def test_graph_list_height_stays_put_when_the_canvas_zooms(monkeypatch):
    """The graph bar keeps the global theme, so zoom does not stretch the list."""
    rects = {}
    _place_editor(rects)
    rects[GRAPH_SELECT_TAG] = ([220, 36], [352, 36])
    engine = _engine(monkeypatch, rects=rects, mouse=(260, 120))
    engine.zoom = 2.5

    popup = engine._graph_select_popup_rect()
    assert popup is not None
    assert popup[3] == 36 + 95

    engine.on_wheel(None, 1)
    engine.zoom_by.assert_not_called()

    engine._pointer = [260.0, 140.0]
    engine.on_wheel(None, 1)
    engine.zoom_by.assert_called_once_with(1.0)


def test_closed_graph_list_does_not_steal_the_canvas_wheel(monkeypatch):
    rects = {}
    _place_editor(rects)
    rects[GRAPH_SELECT_TAG] = ([220, 8], [352, 27])
    engine = _engine(monkeypatch, rects=rects, mouse=(260, 80))

    assert engine._graph_select_popup_rect() is None
    engine.on_wheel(None, 1)
    engine.zoom_by.assert_called_once_with(1.0)
