"""Wheel zoom runs only when the pointer is on empty canvas.

The board rules out its own nodes; the engine rules out every other panel
(``Engine.pointer_elsewhere``), including what a panel hangs over the board
(the file explorer's open graph list, via ``blocks_pointer``). These tests
wire the real panels into an unbooted engine and fake Dear PyGui item state.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from samdesk_canvas.board.display_engine import EDITOR_HOST_TAG, NODE_EDITOR
from samdesk_engine import Engine
from samdesk_canvas.panels.canvas import CanvasPanel
from samdesk_canvas.panels.catalog import CATALOG_TAG, CatalogPanel
from samdesk_canvas.panels.file_explorer import GRAPH_BAR_TAG, SELECT_TAG, FileExplorerPanel
from samdesk_canvas.panels.status import STATUS_BAR_TAG, StatusPanel
from samdesk_canvas.panels.supervisor import SUPERVISOR_PANEL_TAG, SupervisorPanel


def _rig(monkeypatch, *, rects, mouse, hovered=(), children=None, pos_size=(), items=None):
    import dearpygui.dearpygui as dpg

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

    monkeypatch.setattr(dpg, "does_item_exist", exists)
    monkeypatch.setattr(dpg, "is_item_shown", lambda tag: True)
    monkeypatch.setattr(dpg, "get_mouse_pos", lambda local=False: list(mouse))
    monkeypatch.setattr(dpg, "get_item_state", state)
    monkeypatch.setattr(
        dpg,
        "get_item_children",
        lambda tag, slot=None: children.get(tag, []),
    )
    monkeypatch.setattr(
        dpg,
        "get_item_configuration",
        lambda tag: {"items": list(items)} if tag == SELECT_TAG else {},
    )

    canvas = CanvasPanel(SimpleNamespace(members={}))
    explorer = FileExplorerPanel(canvas.board)
    engine = Engine(
        [explorer, CatalogPanel(), canvas, SupervisorPanel(), StatusPanel()]
    )
    for panel in engine.panels():
        panel.attach(engine)
    board = canvas.board
    board.pointer_elsewhere = canvas._pointer_elsewhere
    board._pointer = [float(mouse[0]), float(mouse[1])]
    board.zoom_by = MagicMock()
    board._clamp_scroll = MagicMock()
    return SimpleNamespace(board=board, explorer=explorer, engine=engine)


def _place_editor(rects):
    rects[NODE_EDITOR] = ([200, 40], [900, 700])
    rects[EDITOR_HOST_TAG] = ([200, 40], [900, 700])
    rects[CATALOG_TAG] = ([0, 40], [196, 700])
    rects[SUPERVISOR_PANEL_TAG] = ([908, 40], [1200, 700])
    rects[GRAPH_BAR_TAG] = ([0, 0], [1200, 36])
    rects[STATUS_BAR_TAG] = ([0, 708], [1200, 740])


def test_zero_editor_rect_uses_hover_not_grid_pos(monkeypatch):
    """The node editor's pos is not screen space, and its rect is 0×0."""
    import dearpygui.dearpygui as dpg

    rects = {
        NODE_EDITOR: ([0, 0], [1, 1]),
        EDITOR_HOST_TAG: ([200, 40], [900, 540]),
    }
    board = _rig(monkeypatch, rects=rects, mouse=(40, 200)).board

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

    monkeypatch.setattr(dpg, "get_item_state", lambda tag: state(tag))
    board.on_wheel(None, 1)
    board.zoom_by.assert_not_called()

    monkeypatch.setattr(
        dpg, "get_item_state", lambda tag: state(tag, editor_hovered=True)
    )
    board.on_wheel(None, 1)
    board.zoom_by.assert_called_once_with(1.0)


def test_wheel_does_not_zoom_off_the_canvas(monkeypatch):
    rects = {}
    _place_editor(rects)
    board = _rig(monkeypatch, rects=rects, mouse=(-10, -10)).board

    board.on_wheel(None, 1)

    board.zoom_by.assert_not_called()


def test_wheel_zooms_on_empty_canvas(monkeypatch):
    """The canvas's own slot is not "elsewhere"."""
    rects = {}
    _place_editor(rects)
    rig = _rig(monkeypatch, rects=rects, mouse=(400, 300))

    assert rig.engine.pointer_elsewhere("canvas", (400.0, 300.0)) is False
    rig.board.on_wheel(None, 1)

    rig.board.zoom_by.assert_called_once_with(1.0)
    rig.board._clamp_scroll.assert_called_once()


def test_wheel_does_not_zoom_over_a_node(monkeypatch):
    """The node editor stays hovered while the pointer is over a hosted node."""
    rects = {}
    _place_editor(rects)
    rects["node-a"] = ([350, 250], [550, 450])
    board = _rig(
        monkeypatch,
        rects=rects,
        mouse=(400, 300),
        hovered={NODE_EDITOR, "node-a"},
    ).board
    board.model.members = {"a": SimpleNamespace(hosted_tag=lambda: "node-a")}

    board.on_wheel(None, -1)

    board.zoom_by.assert_not_called()


def test_wheel_does_not_zoom_over_a_node_child(monkeypatch):
    """A log inside a node hovers the inner widget, not the node editor."""
    rects = {}
    _place_editor(rects)
    rects["node-a"] = ([350, 250], [550, 450])
    board = _rig(
        monkeypatch,
        rects=rects,
        mouse=(400, 300),
        hovered={"node-a::log"},
        children={"node-a": {"1": ["node-a::log"]}},
    ).board
    board.model.members = {"a": SimpleNamespace(hosted_tag=lambda: "node-a")}
    # Cursor is on the log. Even if the node rect were missing, the child hover
    # must keep the wheel off the canvas. Drop the node rect to force that path.
    del rects["node-a"]

    assert board._canvas_hovered() is False
    board.on_wheel(None, 1)
    board.zoom_by.assert_not_called()


def test_wheel_does_not_zoom_over_side_panes(monkeypatch):
    rects = {}
    _place_editor(rects)
    board = _rig(
        monkeypatch,
        rects=rects,
        mouse=(40, 200),
        pos_size=(CATALOG_TAG, SUPERVISOR_PANEL_TAG, GRAPH_BAR_TAG, STATUS_BAR_TAG),
    ).board

    board.on_wheel(None, 1)
    board.zoom_by.assert_not_called()

    board._pointer = [1000.0, 200.0]
    board.on_wheel(None, 1)
    board.zoom_by.assert_not_called()


def test_wheel_does_not_zoom_over_a_side_pane_child(monkeypatch):
    """Supervisor logs hover the inner text, not the pane window."""
    rects = {}
    _place_editor(rects)
    # Pointer sits where the editor rect is, and the pane rect is missing, so
    # only the hovered log descendant can keep the wheel off the canvas.
    del rects[SUPERVISOR_PANEL_TAG]
    board = _rig(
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
    ).board

    assert board._canvas_hovered() is False
    board.on_wheel(None, 1)
    board.zoom_by.assert_not_called()


def test_wheel_does_not_zoom_over_the_open_graph_list(monkeypatch):
    """The graph dropdown hangs over the canvas and is not a child of the bar."""
    rects = {}
    _place_editor(rects)
    rects[SELECT_TAG] = ([220, 36], [352, 36])
    rig = _rig(monkeypatch, rects=rects, mouse=(260, 80))

    popup = rig.explorer._graph_select_popup_rect()
    assert popup is not None
    left, top, right, bottom = popup
    assert left <= 260 <= right and top <= 80 <= bottom
    assert rig.explorer.blocks_pointer((260.0, 80.0)) is True

    rig.board.on_wheel(None, 1)
    rig.board.zoom_by.assert_not_called()


def test_wheel_does_not_zoom_over_an_open_node_combo(monkeypatch):
    """A combo list is an ImGui popup, not a child of the node.

    The graph bar used to be the only combo whose open list kept the wheel.
    A node combo hangs the same popup over empty canvas, so the scroll box
    has to claim it or the wheel zooms the graph.
    """
    from samdesk_ui import scroll_box

    rects = {}
    _place_editor(rects)
    rects["model::catalog"] = ([400, 120], [570, 120])
    board = _rig(monkeypatch, rects=rects, mouse=(450, 180)).board
    scroll_box.register_combo("model::catalog")
    try:
        assert scroll_box.claims_wheel((450.0, 180.0)) is True
        board.on_wheel(None, 1)
        board.zoom_by.assert_not_called()

        board._pointer = [700.0, 180.0]
        board.on_wheel(None, 1)
        board.zoom_by.assert_called_once_with(1.0)
    finally:
        scroll_box.forget_prefix("model")


def test_a_closed_combo_does_not_steal_the_canvas_wheel(monkeypatch):
    from samdesk_ui import scroll_box

    rects = {}
    _place_editor(rects)
    rects["model::catalog"] = ([400, 100], [570, 122])
    board = _rig(monkeypatch, rects=rects, mouse=(450, 180)).board
    scroll_box.register_combo("model::catalog")
    try:
        assert scroll_box.combo_popup_rect("model::catalog") is None
        board.on_wheel(None, 1)
        board.zoom_by.assert_called_once_with(1.0)
    finally:
        scroll_box.forget_prefix("model")


def test_a_scroll_well_keeps_the_wheel_off_the_canvas(monkeypatch):
    """A list well that is not inside a hosted node still owns the wheel."""
    from samdesk_ui import scroll_box

    rects = {}
    _place_editor(rects)
    board = _rig(
        monkeypatch,
        rects=rects,
        mouse=(450, 300),
        hovered={"orphan::well"},
    ).board
    scroll_box.register_well("orphan::well")
    try:
        assert scroll_box.claims_wheel((450.0, 300.0)) is True
        board.on_wheel(None, 1)
        board.zoom_by.assert_not_called()
    finally:
        scroll_box.forget_prefix("orphan")


def test_wheel_zooms_beside_an_open_graph_list(monkeypatch):
    rects = {}
    _place_editor(rects)
    rects[SELECT_TAG] = ([220, 36], [352, 36])
    board = _rig(monkeypatch, rects=rects, mouse=(500, 80)).board

    board.on_wheel(None, 1)
    board.zoom_by.assert_called_once_with(1.0)


def test_short_graph_list_leaves_the_canvas_below_it(monkeypatch):
    """Fewer than four graphs means a shorter popup."""
    rects = {}
    _place_editor(rects)
    rects[SELECT_TAG] = ([220, 36], [352, 36])
    rig = _rig(monkeypatch, rects=rects, mouse=(260, 50), items=["only"])

    popup = rig.explorer._graph_select_popup_rect()
    assert popup is not None
    assert popup[3] - popup[1] == 32

    rig.board.on_wheel(None, 1)
    rig.board.zoom_by.assert_not_called()

    rig.board._pointer = [260.0, 80.0]
    rig.board.on_wheel(None, 1)
    rig.board.zoom_by.assert_called_once_with(1.0)


def test_graph_list_height_stays_put_when_the_canvas_zooms(monkeypatch):
    """The graph bar keeps the global theme, so zoom does not stretch the list."""
    rects = {}
    _place_editor(rects)
    rects[SELECT_TAG] = ([220, 36], [352, 36])
    rig = _rig(monkeypatch, rects=rects, mouse=(260, 120))
    rig.board.zoom = 2.5

    popup = rig.explorer._graph_select_popup_rect()
    assert popup is not None
    assert popup[3] == 36 + 95

    rig.board.on_wheel(None, 1)
    rig.board.zoom_by.assert_not_called()

    rig.board._pointer = [260.0, 140.0]
    rig.board.on_wheel(None, 1)
    rig.board.zoom_by.assert_called_once_with(1.0)


def test_closed_graph_list_does_not_steal_the_canvas_wheel(monkeypatch):
    rects = {}
    _place_editor(rects)
    rects[SELECT_TAG] = ([220, 8], [352, 27])
    rig = _rig(monkeypatch, rects=rects, mouse=(260, 80))

    assert rig.explorer._graph_select_popup_rect() is None
    rig.board.on_wheel(None, 1)
    rig.board.zoom_by.assert_called_once_with(1.0)


def test_a_standalone_board_only_checks_its_own_surface(monkeypatch):
    """Without an engine the board has no ``pointer_elsewhere`` and zooms on the editor."""
    rects = {}
    _place_editor(rects)
    board = _rig(monkeypatch, rects=rects, mouse=(40, 200)).board
    board.pointer_elsewhere = None
    rects[EDITOR_HOST_TAG] = ([0, 40], [900, 700])

    board.on_wheel(None, 1)
    board.zoom_by.assert_called_once_with(1.0)
