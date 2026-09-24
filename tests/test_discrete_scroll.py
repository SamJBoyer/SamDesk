"""Mouse-wheel scrolling moves in locked 10px steps."""

from __future__ import annotations

from unittest.mock import MagicMock

from engine.display_engine import GRAPH_WINDOW, DisplayEngine


def _engine(monkeypatch, *, tree, scrolls, maxes, types, hovered, configs, dragging=False):
    import engine.display_engine as de

    def children(tag):
        return list(tree.get(str(tag), []))

    monkeypatch.setattr(de.dpg, "does_item_exist", lambda tag: str(tag) in tree)
    monkeypatch.setattr(de.dpg, "get_item_children", children)
    monkeypatch.setattr(de.dpg, "get_item_type", lambda tag: types.get(str(tag), ""))
    monkeypatch.setattr(
        de.dpg, "get_item_state", lambda tag: {"hovered": str(tag) in hovered}
    )
    monkeypatch.setattr(
        de.dpg, "get_item_configuration", lambda tag: dict(configs.get(str(tag), {}))
    )
    monkeypatch.setattr(
        de.dpg, "get_y_scroll_max", lambda tag: maxes.get(str(tag), (0.0, 0.0))[0]
    )
    monkeypatch.setattr(
        de.dpg, "get_x_scroll_max", lambda tag: maxes.get(str(tag), (0.0, 0.0))[1]
    )
    monkeypatch.setattr(de.dpg, "get_y_scroll", lambda tag: scrolls[str(tag)][0])
    monkeypatch.setattr(de.dpg, "get_x_scroll", lambda tag: scrolls[str(tag)][1])

    def set_y(tag, value, **_kwargs):
        scrolls[str(tag)][0] = float(value)

    def set_x(tag, value, **_kwargs):
        scrolls[str(tag)][1] = float(value)

    def configure(tag, **kwargs):
        configs.setdefault(str(tag), {}).update(kwargs)

    monkeypatch.setattr(de.dpg, "set_y_scroll", set_y)
    monkeypatch.setattr(de.dpg, "set_x_scroll", set_x)
    monkeypatch.setattr(de.dpg, "configure_item", configure)
    monkeypatch.setattr(de.dpg, "is_key_down", lambda _key: False)
    monkeypatch.setattr(de.dpg, "is_mouse_button_down", lambda _btn: dragging)
    return DisplayEngine(MagicMock())


def test_wheel_scrolls_the_hovered_window_by_ten(monkeypatch) -> None:
    body = "catalog_sidebar::body"
    tree = {GRAPH_WINDOW: [body], body: []}
    scrolls = {body: [0.0, 0.0]}
    configs = {body: {"no_scroll_with_mouse": False}}
    engine = _engine(
        monkeypatch,
        tree=tree,
        scrolls=scrolls,
        maxes={body: (80.0, 0.0)},
        types={
            GRAPH_WINDOW: "mvAppItemType::mvWindowAppItem",
            body: "mvAppItemType::mvChildWindow",
        },
        hovered={body},
        configs=configs,
    )

    engine._scroll_at_pointer(-1)
    assert scrolls[body][0] == 10.0
    engine._scroll_at_pointer(-120)
    assert scrolls[body][0] == 20.0
    engine._scroll_at_pointer(1)
    assert scrolls[body][0] == 10.0
    assert configs[body]["no_scroll_with_mouse"] is True


def test_nested_scroll_window_wins(monkeypatch) -> None:
    content = "megadesk::m::content"
    inner = "megadesk::m::issue_scroll"
    tree = {GRAPH_WINDOW: [content], content: [inner], inner: ["row"], "row": []}
    scrolls = {content: [0.0, 0.0], inner: [0.0, 0.0]}
    engine = _engine(
        monkeypatch,
        tree=tree,
        scrolls=scrolls,
        maxes={content: (200.0, 0.0), inner: (40.0, 0.0)},
        types={
            GRAPH_WINDOW: "mvAppItemType::mvWindowAppItem",
            content: "mvAppItemType::mvChildWindow",
            inner: "mvAppItemType::mvChildWindow",
            "row": "mvAppItemType::mvButton",
        },
        hovered={"row"},
        configs={},
    )

    engine._scroll_at_pointer(-1)
    assert scrolls[inner][0] == 10.0
    assert scrolls[content][0] == 0.0


def test_windows_that_refuse_mouse_scroll_stay_put(monkeypatch) -> None:
    row = "megadesk::m::ticket_row"
    tree = {GRAPH_WINDOW: [row], row: []}
    scrolls = {row: [0.0, 0.0]}
    engine = _engine(
        monkeypatch,
        tree=tree,
        scrolls=scrolls,
        maxes={row: (6.0, 0.0)},
        types={
            GRAPH_WINDOW: "mvAppItemType::mvWindowAppItem",
            row: "mvAppItemType::mvChildWindow",
        },
        hovered={row},
        configs={row: {"no_scroll_with_mouse": True}},
    )

    engine._scroll_at_pointer(-1)
    assert scrolls[row][0] == 0.0


def test_editor_host_wheel_is_left_alone(monkeypatch) -> None:
    from engine.display_engine import EDITOR_HOST_TAG

    tree = {GRAPH_WINDOW: [EDITOR_HOST_TAG], EDITOR_HOST_TAG: []}
    scrolls = {EDITOR_HOST_TAG: [0.0, 0.0]}
    engine = _engine(
        monkeypatch,
        tree=tree,
        scrolls=scrolls,
        maxes={EDITOR_HOST_TAG: (50.0, 0.0)},
        types={
            GRAPH_WINDOW: "mvAppItemType::mvWindowAppItem",
            EDITOR_HOST_TAG: "mvAppItemType::mvChildWindow",
        },
        hovered={EDITOR_HOST_TAG},
        configs={},
    )

    engine._scroll_at_pointer(-1)
    assert scrolls[EDITOR_HOST_TAG][0] == 0.0


def test_resting_scroll_snaps_onto_tens(monkeypatch) -> None:
    body = "catalog_sidebar::body"
    tree = {GRAPH_WINDOW: [body], body: []}
    scrolls = {body: [13.0, 0.0]}
    engine = _engine(
        monkeypatch,
        tree=tree,
        scrolls=scrolls,
        maxes={body: (80.0, 0.0)},
        types={
            GRAPH_WINDOW: "mvAppItemType::mvWindowAppItem",
            body: "mvAppItemType::mvChildWindow",
        },
        hovered=set(),
        configs={},
    )

    engine._lock_scroll_positions()
    assert scrolls[body][0] == 10.0

    scrolls[body][0] = 13.0
    dragging = _engine(
        monkeypatch,
        tree=tree,
        scrolls=scrolls,
        maxes={body: (80.0, 0.0)},
        types={
            GRAPH_WINDOW: "mvAppItemType::mvWindowAppItem",
            body: "mvAppItemType::mvChildWindow",
        },
        hovered=set(),
        configs={body: {"no_scroll_with_mouse": True}},
        dragging=True,
    )
    dragging._discrete_scroll_tags.add(body)
    dragging._lock_scroll_positions()
    assert scrolls[body][0] == 13.0


def test_wheel_over_a_list_does_not_zoom(monkeypatch) -> None:
    from engine.display_engine import SIDEBAR_TAG

    body = "catalog_sidebar::body"
    content = "megadesk::m::content"
    tree = {
        GRAPH_WINDOW: [SIDEBAR_TAG, content],
        SIDEBAR_TAG: [body],
        body: [],
        content: [],
    }
    scrolls = {
        body: [0.0, 0.0],
        content: [80.0, 0.0],
        GRAPH_WINDOW: [0.0, 0.0],
    }
    engine = _engine(
        monkeypatch,
        tree=tree,
        scrolls=scrolls,
        maxes={body: (80.0, 0.0), content: (80.0, 0.0)},
        types={
            GRAPH_WINDOW: "mvAppItemType::mvWindowAppItem",
            SIDEBAR_TAG: "mvAppItemType::mvChildWindow",
            body: "mvAppItemType::mvChildWindow",
            content: "mvAppItemType::mvChildWindow",
        },
        hovered={body},
        configs={},
    )
    engine.model.members = {}
    zoomed: list[float] = []
    engine.zoom_by = lambda delta, origin=None: zoomed.append(delta)

    engine.on_wheel(None, -1)
    assert scrolls[body][0] == 10.0
    assert zoomed == []

    # The catalog list is already at the end. The notch still must not zoom.
    scrolls[body][0] = 80.0
    engine.on_wheel(None, -1)
    assert scrolls[body][0] == 80.0
    assert zoomed == []

    # A node list that can still move takes the notch.
    engine._is_hovered = lambda tag: tag == content
    engine.on_wheel(None, 1)
    assert scrolls[content][0] == 70.0
    assert zoomed == []

    # Past the end of that list, the same wheel zooms the graph.
    scrolls[content][0] = 80.0
    engine.on_wheel(None, -1)
    assert scrolls[content][0] == 80.0
    assert zoomed == [-1.0]
