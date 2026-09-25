"""Five-slot dock: a top bar, a left / center / right row, and a bottom strip.

::

    ┌ menu bar ─────────────────────────────────────┐
    │ top                                           │
    ├──────────┬─────────────────────────┬──────────┤
    │ left     │ center                  │ right    │
    ├──────────┴─────────────────────────┴──────────┤
    │ bottom                                        │
    └───────────────────────────────────────────────┘

Side slots collapse to a rail that keeps their header button.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import dearpygui.dearpygui as dpg
from megadesk_contracts.chrome import CHROME, MUTED

from megadesk_engine.display import editor_host_height

ENGINE_WINDOW = "engine_window"
ENGINE_MENU_BAR = "engine_menu"
ENGINE_ROW = "engine_row"

PANE_RAIL_THEME = "theme::pane_rail"
PANE_TOGGLE_THEME = "theme::pane_toggle"

PANE_HEADER_HEIGHT = 22
COLLAPSED_PANEL_WIDTH = 108
TOP_BAR_HEIGHT = 36
MIN_CENTER_WIDTH = 160
WINDOW_PAD = 24
PANE_GAP = 8


@dataclass(frozen=True)
class DockLayout:
    """Pixel sizes for one viewport. A side width is 0 when that slot is empty."""

    width: int
    height: int
    left: int
    center: int
    right: int
    row: int


def dock_layout(
    viewport_width: int,
    viewport_height: int,
    *,
    left: Optional[int],
    right: Optional[int],
) -> DockLayout:
    """Split the viewport. ``left`` / ``right`` are the side widths, None if empty."""
    sides = [int(w) for w in (left, right) if w is not None]
    gaps = PANE_GAP * len(sides)
    center = max(
        MIN_CENTER_WIDTH, int(viewport_width) - sum(sides) - WINDOW_PAD - gaps
    )
    return DockLayout(
        width=int(viewport_width),
        height=int(viewport_height),
        left=int(left or 0),
        center=center,
        right=int(right or 0),
        row=editor_host_height(viewport_height),
    )


def ensure_rail_themes() -> None:
    """Side-rail background and header button themes (flat chrome)."""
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
