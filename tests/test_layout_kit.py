"""Layout kit tokens, width math, and LayoutScope recording — no display needed."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from samdesk_contracts import layout

STYLE = (
    Path(__file__).resolve().parent.parent / "docs" / "humans" / "specs" / "STYLE.md"
).read_text(encoding="utf-8")


def test_width_tokens_match_style_guide() -> None:
    match = re.search(r"cluster around \*\*([\d /]+)\*\*", STYLE)
    assert match, "STYLE.md lost its width cluster line"
    widths = {int(w) for w in match.group(1).split("/")}
    assert widths == set(layout.ALLOWED_WIDTHS)
    assert (layout.W_XS, layout.W_S, layout.W_M, layout.W_L, layout.W_XL) == (
        160,
        170,
        216,
        220,
        320,
    )
    assert isinstance(layout.ALLOWED_WIDTHS, frozenset)


def test_spacing_and_rounding_match_style_guide() -> None:
    def pair(label: str) -> tuple[int, int]:
        found = re.search(label + r" \*\*(\d+)×(\d+)\*\*", STYLE, re.IGNORECASE)
        assert found, f"STYLE.md lost {label!r}"
        return int(found.group(1)), int(found.group(2))

    assert layout.ITEM_SPACING == pair("Item spacing")
    assert layout.NODE_PADDING == pair("node padding")
    assert layout.FRAME_PADDING == pair("frame padding")
    assert f"**{layout.ROUND_CONTROL}** on frames" in STYLE
    assert f"**{layout.ROUND_NODE}** on node corners" in STYLE


@pytest.mark.parametrize(
    "fixed,total",
    [((), 320), ((16,), 320), ((170, 170), 320), ((320, 320, 320), 160), ((0,), 0)],
)
def test_fit_width_never_goes_negative(fixed, total) -> None:
    width = layout.fit_width(*fixed, total=total)
    assert width >= 0
    if width:
        assert width + sum(fixed) + layout.ITEM_SPACING[0] * len(fixed) == total


def test_fit_width_leaves_one_gap_per_fixed_cell() -> None:
    assert layout.fit_width(layout.LAMP) == layout.W_XL - layout.LAMP - layout.ITEM_SPACING[0]
    assert layout.fit_width() == layout.W_XL


def test_well_height_counts_rows_and_gaps() -> None:
    one = layout.well_height(1)
    assert one == layout.ROW_H + 2 * layout.FRAME_PADDING[1]
    assert layout.well_height(3) - one == 2 * (layout.ROW_H + layout.ITEM_SPACING[1])


@pytest.fixture
def dpg_context():
    import dearpygui.dearpygui as dpg

    dpg.create_context()
    try:
        with dpg.window(tag="kit_window"):
            yield dpg
    finally:
        dpg.destroy_context()


def test_layout_scope_records_what_the_builders_create(dpg_context) -> None:
    dpg = dpg_context
    scope = layout.LayoutScope()
    with scope:
        layout.button("kit_window", "kit_btn", "go", tooltip="go now")
        layout.combo("kit_window", "kit_combo", ["a", "b"], layout.W_M, tooltip="pick")
        layout.list_well("kit_window", "kit_well", rows=3)
        layout.list_row(
            "kit_well",
            "kit_row",
            [
                ("input", layout.FLEX, "kit_flex", {"tooltip": "type"}),
                ("button", layout.W_XS, "kit_row_btn", {"label": "send"}),
                ("lamp", layout.LAMP, "kit_lamp", {"dot": "kit_dot"}),
            ],
        )
        layout.status_line("kit_window", "kit_status", "idle")

    recorded = {tag: (w, h) for tag, w, h in scope.zoomable_items()}
    flex_w = layout.fit_width(
        layout.W_XS, layout.LAMP, total=layout.well_inner_width()
    )
    assert recorded == {
        "kit_btn": (layout.W_S, layout.ROW_H),
        "kit_combo": (layout.W_M, None),
        "kit_well": (layout.W_XL, layout.well_height(3)),
        "kit_flex": (flex_w, None),
        "kit_row_btn": (layout.W_XS, layout.ROW_H),
        "kit_lamp": (layout.LAMP, layout.ROW_H),
    }
    from samdesk_contracts import scroll_box

    assert "kit_combo" in scroll_box._COMBOS
    assert "kit_well" in scroll_box._WELLS
    assert layout.is_flex("kit_flex") and not layout.is_flex("kit_row_btn")
    assert dpg.get_item_configuration("kit_flex")["width"] == flex_w
    assert dpg.does_item_exist("kit_btn::tip")
    assert dpg.does_item_exist("kit_lamp::hover::tip") is False
    assert dpg.does_item_exist("kit_dot")


def test_layout_scope_zoom_scales_recorded_items(dpg_context) -> None:
    dpg = dpg_context
    scope = layout.LayoutScope()
    with scope:
        layout.button("kit_window", "zoom_btn", "go")
        layout.lamp("kit_window", "zoom_lamp", "zoom_dot")
    scope.apply_zoom(2.0)
    btn = dpg.get_item_configuration("zoom_btn")
    assert (btn["width"], btn["height"]) == (2 * layout.W_S, 2 * layout.ROW_H)
    dot = dpg.get_item_configuration("zoom_dot")
    assert dot["radius"] == pytest.approx(2 * layout.LAMP_RADIUS)
    assert list(dot["center"]) == pytest.approx([float(layout.LAMP), float(layout.ROW_H)])


def test_list_row_refuses_two_flex_cells(dpg_context) -> None:
    with pytest.raises(ValueError):
        layout.list_row(
            "kit_window",
            "bad_row",
            [("input", layout.FLEX, "a"), ("input", layout.FLEX, "b")],
        )


def test_body_theme_is_built_once(dpg_context) -> None:
    assert layout.node_body_theme() == layout.node_body_theme()


def test_well_inner_width_subtracts_frame_padding() -> None:
    assert layout.well_inner_width() == layout.W_XL - 2 * layout.FRAME_PADDING[0]
    assert layout.well_inner_width(100) == 100 - 2 * layout.FRAME_PADDING[0]


def test_wheel_zoom_keeps_a_well_from_scrolling() -> None:
    """Independent rounding used to make the row wider and taller than the well."""
    from samdesk_contracts.zoom import scaled_size, snap_style, zoom_after_wheel

    fixed = (layout.W_XS, layout.LAMP)
    base_flex = layout.fit_width(*fixed, total=layout.well_inner_width())
    saw_wide = False
    saw_tall = False
    zoom = 1.0
    steps = [zoom]
    for _ in range(10):
        zoom = zoom_after_wheel(zoom, 1)
        steps.append(zoom)
    zoom = 1.0
    for _ in range(10):
        zoom = zoom_after_wheel(zoom, -1)
        steps.append(zoom)

    for zoom in steps:
        pad_x = int(snap_style(layout.FRAME_PADDING[0] * zoom, layout.FRAME_PADDING[0]))
        gap_x = int(snap_style(layout.ITEM_SPACING[0] * zoom, layout.ITEM_SPACING[0]))
        available = scaled_size(layout.W_XL, zoom) - 2 * pad_x
        flex = layout.fitted_flex_width(fixed, layout.W_XL, zoom)
        needed = flex + sum(scaled_size(w, zoom) for w in fixed) + gap_x * len(fixed)
        assert needed == available

        old = (
            scaled_size(base_flex, zoom)
            + sum(scaled_size(w, zoom) for w in fixed)
            + gap_x * len(fixed)
        )
        saw_wide = saw_wide or old > available

        pad_y = int(snap_style(layout.FRAME_PADDING[1] * zoom, layout.FRAME_PADDING[1]))
        gap_y = int(snap_style(layout.ITEM_SPACING[1] * zoom, layout.ITEM_SPACING[1]))
        row = layout.fitted_row_height(zoom)
        content_h = 3 * row + 2 * gap_y
        assert layout.fitted_well_height(3, zoom) == content_h + 2 * pad_y
        old_h = scaled_size(layout.well_height(3), zoom)
        old_content = 3 * scaled_size(layout.ROW_H, zoom) + 2 * gap_y
        saw_tall = saw_tall or old_content + 2 * pad_y > old_h

    assert saw_wide and saw_tall
    assert layout.fitted_well_height(3, 1.0) == layout.well_height(3)
    assert layout.fitted_row_height(1.0) == layout.ROW_H


def test_apply_zoom_refits_a_well_and_leaves_an_explicit_total(dpg_context) -> None:
    dpg = dpg_context
    scope = layout.LayoutScope()
    with scope:
        layout.list_well("kit_window", "z_well", rows=3)
        layout.list_row(
            "z_well",
            "z_row",
            [
                ("input", layout.FLEX, "z_flex"),
                ("button", layout.W_XS, "z_btn", {"label": "send"}),
                ("lamp", layout.LAMP, "z_lamp", {"dot": "z_dot"}),
            ],
        )
        layout.list_row(
            "z_well",
            "z_full",
            [("input", layout.FLEX, "z_full_flex")],
            total=layout.W_XL,
        )
    zoom = 1.21
    scope.apply_zoom(zoom)
    from samdesk_contracts.zoom import scaled_size

    assert dpg.get_item_configuration("z_flex")["width"] == layout.fitted_flex_width(
        (layout.W_XS, layout.LAMP), layout.W_XL, zoom
    )
    assert dpg.get_item_configuration("z_well")["height"] == layout.fitted_well_height(3, zoom)
    assert dpg.get_item_configuration("z_btn")["height"] == layout.fitted_row_height(zoom)
    assert dpg.get_item_configuration("z_lamp")["height"] == layout.fitted_row_height(zoom)
    dot = dpg.get_item_configuration("z_dot")
    assert list(dot["center"]) == pytest.approx(
        [scaled_size(layout.LAMP, zoom) / 2.0, layout.fitted_row_height(zoom) / 2.0]
    )
    # An explicit total stays on the plain scale; it does not shrink to the well.
    assert dpg.get_item_configuration("z_full_flex")["width"] == scaled_size(layout.W_XL, zoom)


def test_row_on_its_own_scope_refits_into_the_well(dpg_context) -> None:
    """Merge Manager builds each conflict row on a scope the well is not on."""
    dpg = dpg_context
    from samdesk_contracts.zoom import scaled_size, zoom_after_wheel

    layout.list_well("kit_window", "sep_well", rows=3, scope=layout.LayoutScope())
    scope = layout.LayoutScope()
    layout.list_row(
        "sep_well",
        "sep_row",
        [
            ("lamp", layout.LAMP, "sep_lamp", {"dot": "sep_dot"}),
            ("button", layout.FLEX, "sep_btn", {"label": "branch"}),
        ],
        scope=scope,
    )
    zoom = zoom_after_wheel(1.0, -1)
    scope.apply_zoom(zoom)
    fitted = layout.fitted_flex_width((layout.LAMP,), layout.W_XL, zoom)
    base = layout.fit_width(layout.LAMP, total=layout.well_inner_width())
    assert dpg.get_item_configuration("sep_btn")["width"] == fitted
    assert fitted != scaled_size(base, zoom)
    assert dpg.get_item_configuration("sep_btn")["height"] == layout.fitted_row_height(zoom)


def test_work_dispatcher_well_uses_the_fitted_height(dpg_context) -> None:
    """The ticket board's visible row count is applied by hand, after zoom snapping."""
    dpg = dpg_context
    from samdesk_contracts.zoom import scaled_size, zoom_after_wheel
    from work_dispatcher_app import IssueTicket, WorkDispatcher

    node = WorkDispatcher.__new__(WorkDispatcher)
    node._root_tag = "board"
    node._zoom = zoom_after_wheel(1.0, -1)
    node._max_depth = 5
    node._tickets = {
        1: IssueTicket(1, "a", "", ""),
        2: IssueTicket(2, "b", "", ""),
        3: IssueTicket(3, "c", "", ""),
    }
    dpg.add_child_window(parent="kit_window", tag="board::ticket_scroll", width=10, height=10)
    node._apply_layout()
    cfg = dpg.get_item_configuration("board::ticket_scroll")
    assert cfg["height"] == layout.fitted_well_height(5, node._zoom)
    assert cfg["width"] == scaled_size(layout.W_XL, node._zoom)
    assert cfg["show"] is True
    node._tickets = {}
    node._apply_layout()
    empty = dpg.get_item_configuration("board::ticket_scroll")
    assert empty["show"] is True
    assert empty["height"] == cfg["height"]


def test_merge_board_well_uses_the_fitted_height(dpg_context) -> None:
    """The board's visible row count is applied by hand, after zoom snapping."""
    dpg = dpg_context
    from merge_manager_app import MergeManager
    from samdesk_contracts.zoom import scaled_size, zoom_after_wheel

    node = MergeManager.__new__(MergeManager)
    node._root_tag = "board"
    node._zoom = zoom_after_wheel(1.0, -1)
    node._max_depth = 5
    node._rows = {1: None, 2: None, 3: None}
    dpg.add_child_window(parent="kit_window", tag="board::issue_scroll", width=10, height=10)
    node._apply_layout()
    cfg = dpg.get_item_configuration("board::issue_scroll")
    assert cfg["height"] == layout.fitted_well_height(5, node._zoom)
    assert cfg["width"] == scaled_size(layout.W_XL, node._zoom)
    assert cfg["show"] is True
    node._rows = {}
    node._apply_layout()
    empty = dpg.get_item_configuration("board::issue_scroll")
    assert empty["show"] is True
    assert empty["height"] == cfg["height"]


def test_list_row_inside_a_well_uses_the_inner_width(dpg_context) -> None:
    dpg = dpg_context
    with layout.LayoutScope():
        layout.list_well("kit_window", "fit_well", rows=1)
        layout.list_row(
            "fit_well",
            "fit_row",
            [
                ("input", layout.FLEX, "fit_flex"),
                ("button", layout.W_XS, "fit_btn", {"label": "ok"}),
            ],
        )
        layout.list_row(
            "fit_well",
            "full_row",
            [("input", layout.FLEX, "full_flex")],
            total=layout.W_XL,
        )
    flex = dpg.get_item_configuration("fit_flex")["width"]
    btn = dpg.get_item_configuration("fit_btn")["width"]
    assert flex + btn + layout.ITEM_SPACING[0] == layout.well_inner_width()
    assert dpg.get_item_configuration("full_flex")["width"] == layout.W_XL


def test_a_released_scope_forgets_its_zoom_maps(dpg_context) -> None:
    dpg = dpg_context
    _ = dpg
    scope = layout.LayoutScope()
    with scope:
        layout.list_well("kit_window", "node::well", rows=1)
        layout.list_row(
            "node::well",
            "node::row",
            [("input", layout.FLEX, "node::flex")],
        )
    assert layout.is_flex("node::flex")
    assert "node::well" in layout._WELL_INNER
    assert "node::well" in layout._WELL_OUTER
    scope.release()
    assert not layout.is_flex("node::flex")
    assert "node::well" not in layout._WELL_INNER
    assert "node::well" not in layout._WELL_OUTER

    with layout.LayoutScope():
        layout.list_well("kit_window", "kept::well", rows=1)
        layout.list_row(
            "kept::well",
            "kept::row",
            [("input", layout.FLEX, "kept::flex")],
        )
        layout.list_well("kit_window", "gone::well", rows=1)
        layout.list_row(
            "gone::well",
            "gone::row",
            [("input", layout.FLEX, "gone::flex")],
        )
    from samdesk_contracts import scroll_box

    assert "gone::well" in scroll_box._WELLS
    assert "kept::well" in scroll_box._WELLS
    layout.forget_prefix("gone")
    assert layout.is_flex("kept::flex")
    assert "kept::well" in layout._WELL_OUTER
    assert not layout.is_flex("gone::flex")
    assert "gone::well" not in layout._WELL_INNER
    assert "gone::well" not in scroll_box._WELLS
    assert "kept::well" in scroll_box._WELLS
    layout.forget_prefix("kept")
    assert "kept::well" not in scroll_box._WELLS


def test_a_text_field_inside_a_focused_group_keeps_the_key(monkeypatch) -> None:
    """Delete must see the input Dear PyGui hides under the group's focus."""
    import dearpygui.dearpygui as dpg

    kinds = {
        "body": "mvAppItemType::mvGroup",
        "col": "mvAppItemType::mvGroup",
        "search": "mvAppItemType::mvInputText",
        "depth": "mvAppItemType::mvInputInt",
    }
    children = {"body": ["col"], "col": ["search", "depth"]}
    state = {
        "search": {"active": True, "focused": True},
        "depth": {"active": False, "focused": False},
    }
    monkeypatch.setattr(dpg, "get_focused_item", lambda: "body")
    monkeypatch.setattr(dpg, "get_item_type", lambda item: kinds.get(item, ""))
    monkeypatch.setattr(
        dpg, "get_item_children", lambda item, slot=1: children.get(item, [])
    )
    monkeypatch.setattr(dpg, "get_item_state", lambda item: dict(state.get(item, {})))

    assert layout.claims_keyboard("InputText", "InputInt", "InputFloat")

    state["search"] = {"active": False, "focused": False}
    assert not layout.claims_keyboard("InputText", "InputInt", "InputFloat")

    monkeypatch.setattr(dpg, "get_focused_item", lambda: "search")
    assert layout.claims_keyboard("InputText", "InputInt", "InputFloat")
