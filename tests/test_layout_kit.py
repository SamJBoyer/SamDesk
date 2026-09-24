"""Layout kit tokens, width math, and LayoutScope recording — no display needed."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from megadesk_contracts import layout

STYLE = (Path(__file__).resolve().parent.parent / "Docs" / "STYLE.md").read_text(encoding="utf-8")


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


def test_fitted_well_height_matches_scaled_pieces() -> None:
    """Rounding the whole well shortens it vs the rows Dear PyGui actually draws."""
    from megadesk_contracts.zoom import scaled_size, snap_style

    assert layout.fitted_well_height(4, 1) == layout.well_height(4)
    zoom = 1.21
    assert layout.fitted_well_height(3, zoom) != scaled_size(layout.well_height(3), zoom)

    outer = scaled_size(layout.W_XL, 0.909)
    lamp = scaled_size(layout.LAMP, 0.909)
    flex = layout.fitted_flex_width((lamp,), outer=outer, zoom=0.909)
    gap = int(snap_style(layout.ITEM_SPACING[0] * 0.909, layout.ITEM_SPACING[0]))
    pad = int(snap_style(layout.FRAME_PADDING[0] * 0.909, layout.FRAME_PADDING[0]))
    assert lamp + gap + flex == outer - 2 * pad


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
