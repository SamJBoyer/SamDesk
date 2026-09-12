"""Dear PyGui theme: Aether night-studio tokens on the MegaDesk host."""

from __future__ import annotations

import logging

import dearpygui.dearpygui as dpg
from megadesk_contracts.chrome import (
    BUTTON,
    CHROME,
    FRAME,
    GRID_BG,
    GRID_LINE,
    GRID_PRIMARY,
    HAIRLINE,
    INK,
    LIVE,
    LIVE_ACTIVE,
    LIVE_HOVER,
    MUTED,
    NODE_BG,
    NODE_HOVER,
    NODE_SELECTED,
    PAPER,
    POPUP,
    SIGNAL,
    costume_for,
)

from engine import fonts
from engine.zoom import GRID_BASE, grid_spacing, snap_style

log = logging.getLogger("megadesk.canvas")

LIVE_BTN_THEME = "theme::live_btn"
PANE_RAIL_THEME = "theme::pane_rail"
PANE_TOGGLE_THEME = "theme::pane_toggle"
_NODE_THEMES: dict[str, int | str] = {}
_STYLE_ZOOM: list[tuple[object, float, float | None]] = []
_GRID_SPACING_ITEM: object | None = None
FONT_PATH: str | None = None


def bind_ui_fonts() -> None:
    global FONT_PATH
    regular, bold = fonts.resolve_ui_fonts()
    FONT_PATH = regular
    if regular is None:
        return
    try:
        if not dpg.does_item_exist("font_registry"):
            with dpg.font_registry(tag="font_registry"):
                dpg.add_font(regular, 16, tag="font_body")
                dpg.add_font(bold or regular, 18, tag="font_title")
                for size in range(8, 41):
                    dpg.add_font(regular, size, tag=f"font_node_{size}")
        dpg.bind_font("font_body")
    except Exception:
        log.exception("could not load fonts")
        FONT_PATH = None


def zoomable_style(target, x, y=None, category=0):
    """Theme style whose value scales with graph zoom."""
    if y is None:
        item = dpg.add_theme_style(target, x, category=category)
        _STYLE_ZOOM.append((item, float(x), None))
    else:
        item = dpg.add_theme_style(target, x, y, category=category)
        _STYLE_ZOOM.append((item, float(x), float(y)))
    return item


def apply_theme_zoom(zoom: float) -> None:
    for item, x, y in _STYLE_ZOOM:
        if not dpg.does_item_exist(item):
            continue
        if y is None:
            snapped = snap_style(x * zoom, x)
            dpg.set_value(item, [snapped, snapped])
        else:
            dpg.set_value(
                item,
                [snap_style(x * zoom, x), snap_style(y * zoom, y)],
            )
    if _GRID_SPACING_ITEM is not None and dpg.does_item_exist(_GRID_SPACING_ITEM):
        spacing = float(grid_spacing(zoom))
        dpg.set_value(_GRID_SPACING_ITEM, [spacing, spacing])


def apply_global_theme() -> None:
    """Ink navy workbench. Anti-aliased lines belong to the caller."""
    global _GRID_SPACING_ITEM
    with dpg.theme() as theme:
        with dpg.theme_component(dpg.mvAll):
            dpg.add_theme_color(dpg.mvThemeCol_WindowBg, INK)
            dpg.add_theme_color(dpg.mvThemeCol_ChildBg, INK)
            dpg.add_theme_color(dpg.mvThemeCol_PopupBg, POPUP)
            dpg.add_theme_color(dpg.mvThemeCol_Border, HAIRLINE)
            dpg.add_theme_color(dpg.mvThemeCol_Text, PAPER)
            dpg.add_theme_color(dpg.mvThemeCol_TextDisabled, MUTED)
            dpg.add_theme_color(dpg.mvThemeCol_FrameBg, FRAME)
            dpg.add_theme_color(dpg.mvThemeCol_FrameBgHovered, (32, 40, 56, 255))
            dpg.add_theme_color(dpg.mvThemeCol_FrameBgActive, (40, 52, 72, 255))
            dpg.add_theme_color(dpg.mvThemeCol_Button, BUTTON)
            dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (44, 62, 84, 255))
            dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (20, 140, 160, 255))
            dpg.add_theme_color(dpg.mvThemeCol_Header, (28, 36, 52, 255))
            dpg.add_theme_color(dpg.mvThemeCol_HeaderHovered, (44, 58, 82, 255))
            dpg.add_theme_color(dpg.mvThemeCol_HeaderActive, (28, 44, 64, 255))
            dpg.add_theme_color(dpg.mvThemeCol_CheckMark, SIGNAL)
            dpg.add_theme_color(dpg.mvThemeCol_SliderGrab, SIGNAL)
            dpg.add_theme_color(dpg.mvThemeCol_SliderGrabActive, (180, 245, 255, 255))
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarBg, CHROME)
            dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrab, HAIRLINE)
            dpg.add_theme_color(dpg.mvThemeCol_Separator, HAIRLINE)
            dpg.add_theme_color(dpg.mvThemeCol_MenuBarBg, CHROME)
            dpg.add_theme_color(dpg.mvThemeCol_TitleBg, CHROME)
            dpg.add_theme_color(dpg.mvThemeCol_TitleBgActive, (18, 24, 38, 255))
            dpg.add_theme_color(dpg.mvThemeCol_Tab, (18, 22, 32, 255))
            dpg.add_theme_color(dpg.mvThemeCol_TabActive, (28, 44, 64, 255))
            dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, 4)
            dpg.add_theme_style(dpg.mvStyleVar_WindowRounding, 0)
            dpg.add_theme_style(dpg.mvStyleVar_ChildRounding, 0)
            dpg.add_theme_style(dpg.mvStyleVar_GrabRounding, 3)
            dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing, 8, 5)
            dpg.add_theme_style(dpg.mvStyleVar_WindowPadding, 10, 8)
            dpg.add_theme_style(dpg.mvStyleVar_FramePadding, 4, 3)

        with dpg.theme_component(dpg.mvAll):
            dpg.add_theme_color(
                dpg.mvNodeCol_GridBackground, GRID_BG, category=dpg.mvThemeCat_Nodes
            )
            dpg.add_theme_color(
                dpg.mvNodeCol_GridLine, GRID_LINE, category=dpg.mvThemeCat_Nodes
            )
            dpg.add_theme_color(
                dpg.mvNodesCol_GridLinePrimary, GRID_PRIMARY, category=dpg.mvThemeCat_Nodes
            )
            dpg.add_theme_color(
                dpg.mvNodeCol_BoxSelector, (64, 220, 255, 28), category=dpg.mvThemeCat_Nodes
            )
            dpg.add_theme_color(
                dpg.mvNodeCol_BoxSelectorOutline,
                (64, 220, 255, 170),
                category=dpg.mvThemeCat_Nodes,
            )
            dpg.add_theme_color(
                dpg.mvNodesCol_MiniMapBackground,
                (8, 10, 16, 210),
                category=dpg.mvThemeCat_Nodes,
            )
            dpg.add_theme_color(
                dpg.mvNodesCol_MiniMapOutline,
                (64, 220, 255, 160),
                category=dpg.mvThemeCat_Nodes,
            )
            dpg.add_theme_color(
                dpg.mvNodesCol_MiniMapCanvas,
                (64, 220, 255, 40),
                category=dpg.mvThemeCat_Nodes,
            )
            dpg.add_theme_color(
                dpg.mvNodesCol_MiniMapNodeBackground,
                (40, 48, 68, 255),
                category=dpg.mvThemeCat_Nodes,
            )
            dpg.add_theme_color(
                dpg.mvNodesCol_MiniMapLink, SIGNAL, category=dpg.mvThemeCat_Nodes
            )
            _GRID_SPACING_ITEM = dpg.add_theme_style(
                dpg.mvNodeStyleVar_GridSpacing,
                GRID_BASE,
                category=dpg.mvThemeCat_Nodes,
            )
            zoomable_style(
                dpg.mvNodeStyleVar_NodeCornerRounding, 7, category=dpg.mvThemeCat_Nodes
            )
            zoomable_style(
                dpg.mvNodeStyleVar_NodePadding, 10, 8, category=dpg.mvThemeCat_Nodes
            )
            zoomable_style(
                dpg.mvNodeStyleVar_NodeBorderThickness,
                1.4,
                category=dpg.mvThemeCat_Nodes,
            )
            zoomable_style(
                dpg.mvNodeStyleVar_LinkThickness, 2.6, category=dpg.mvThemeCat_Nodes
            )
            dpg.add_theme_style(
                dpg.mvNodeStyleVar_LinkLineSegmentsPerLength,
                0.15,
                category=dpg.mvThemeCat_Nodes,
            )
            zoomable_style(
                dpg.mvNodeStyleVar_PinCircleRadius, 6.5, category=dpg.mvThemeCat_Nodes
            )
            zoomable_style(
                dpg.mvNodeStyleVar_PinQuadSideLength, 8.5, category=dpg.mvThemeCat_Nodes
            )
            zoomable_style(
                dpg.mvNodeStyleVar_PinTriangleSideLength,
                11,
                category=dpg.mvThemeCat_Nodes,
            )
            zoomable_style(
                dpg.mvNodeStyleVar_PinHoverRadius, 12, category=dpg.mvThemeCat_Nodes
            )
            zoomable_style(
                dpg.mvNodeStyleVar_PinOffset, 4, category=dpg.mvThemeCat_Nodes
            )

        with dpg.theme_component(dpg.mvPlot):
            dpg.add_theme_color(
                dpg.mvPlotCol_PlotBg, CHROME, category=dpg.mvThemeCat_Plots
            )
            dpg.add_theme_color(
                dpg.mvPlotCol_FrameBg, CHROME, category=dpg.mvThemeCat_Plots
            )
            dpg.add_theme_color(
                dpg.mvPlotCol_PlotBorder, (30, 36, 50, 255), category=dpg.mvThemeCat_Plots
            )
            dpg.add_theme_color(dpg.mvPlotCol_Line, SIGNAL, category=dpg.mvThemeCat_Plots)

    dpg.bind_theme(theme)

    if not dpg.does_item_exist(LIVE_BTN_THEME):
        with dpg.theme(tag=LIVE_BTN_THEME):
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, LIVE)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, LIVE_HOVER)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, LIVE_ACTIVE)
                dpg.add_theme_color(dpg.mvThemeCol_Text, PAPER)

    if not dpg.does_item_exist(PANE_RAIL_THEME):
        with dpg.theme(tag=PANE_RAIL_THEME):
            with dpg.theme_component(dpg.mvAll):
                dpg.add_theme_style(dpg.mvStyleVar_WindowPadding, 4, 4)
                dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing, 4, 4)
                dpg.add_theme_color(dpg.mvThemeCol_ChildBg, CHROME)

    if not dpg.does_item_exist(PANE_TOGGLE_THEME):
        with dpg.theme(tag=PANE_TOGGLE_THEME):
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, CHROME)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (44, 62, 84, 255))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (20, 140, 160, 255))
                dpg.add_theme_color(dpg.mvThemeCol_Text, MUTED)


def node_theme_for(name: str):
    """Per-node identity theme (title bar + outline). Cached by node name."""
    existing = _NODE_THEMES.get(name)
    if existing is not None and dpg.does_item_exist(existing):
        return existing
    costume = costume_for(name)
    with dpg.theme() as theme:
        with dpg.theme_component(dpg.mvAll):
            dpg.add_theme_color(
                dpg.mvNodeCol_TitleBar, costume.title_color, category=dpg.mvThemeCat_Nodes
            )
            dpg.add_theme_color(
                dpg.mvNodeCol_TitleBarHovered,
                costume.hover_color,
                category=dpg.mvThemeCat_Nodes,
            )
            dpg.add_theme_color(
                dpg.mvNodeCol_TitleBarSelected,
                costume.hover_color,
                category=dpg.mvThemeCat_Nodes,
            )
            dpg.add_theme_color(
                dpg.mvNodeCol_NodeBackground, NODE_BG, category=dpg.mvThemeCat_Nodes
            )
            dpg.add_theme_color(
                dpg.mvNodeCol_NodeBackgroundHovered,
                NODE_HOVER,
                category=dpg.mvThemeCat_Nodes,
            )
            dpg.add_theme_color(
                dpg.mvNodeCol_NodeBackgroundSelected,
                NODE_SELECTED,
                category=dpg.mvThemeCat_Nodes,
            )
            dpg.add_theme_color(
                dpg.mvNodeCol_NodeOutline, costume.title_color, category=dpg.mvThemeCat_Nodes
            )
            zoomable_style(dpg.mvStyleVar_ItemSpacing, 8, 5)
            zoomable_style(dpg.mvStyleVar_FramePadding, 4, 3)
            zoomable_style(dpg.mvStyleVar_FrameRounding, 4)
    _NODE_THEMES[name] = theme
    return theme


def reset_node_themes() -> None:
    global _GRID_SPACING_ITEM
    _NODE_THEMES.clear()
    _STYLE_ZOOM.clear()
    _GRID_SPACING_ITEM = None
