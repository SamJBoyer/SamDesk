"""Resolve a UI typeface on Windows and Linux without baking in one OS path."""

from __future__ import annotations

import os
from pathlib import Path

_REGULAR_FALLBACKS = (
    Path(r"C:\Windows\Fonts\segoeui.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
    Path("/usr/share/fonts/truetype/freefont/FreeSans.ttf"),
)

_BOLD_FALLBACKS = (
    Path(r"C:\Windows\Fonts\segoeuib.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"),
)


def font_candidates(kind: str = "regular") -> list[Path]:
    env_key = "MEGADESK_FONT_BOLD" if kind == "bold" else "MEGADESK_FONT"
    fallbacks = _BOLD_FALLBACKS if kind == "bold" else _REGULAR_FALLBACKS
    paths: list[Path] = []
    override = os.environ.get(env_key)
    if override:
        paths.append(Path(override))
    paths.extend(fallbacks)
    return paths


def first_font_file(candidates: list[Path] | None = None) -> str | None:
    for path in candidates or font_candidates("regular"):
        try:
            if path.is_file():
                return str(path)
        except OSError:
            continue
    return None


def resolve_ui_fonts() -> tuple[str | None, str | None]:
    regular = first_font_file(font_candidates("regular"))
    bold = first_font_file(font_candidates("bold"))
    if bold is None:
        bold = regular
    return regular, bold


# Node attributes live in slot 1, so zoom must walk every child slot. Drawlists,
# plots, and themes are not text widgets; their children are also rebuilt every
# frame and will raise "Item not found" if we bind fonts onto stale ids.
_FONT_CONTAINERS = frozenset(
    {
        "mvAppItemType::mvNode",
        "mvAppItemType::mvNodeAttribute",
        "mvAppItemType::mvGroup",
        "mvAppItemType::mvChildWindow",
        "mvAppItemType::mvWindowAppItem",
    }
)


def skips_font_bind(itype: str) -> bool:
    if not itype:
        return True
    if itype.startswith("mvAppItemType::mvDraw"):
        return True
    if itype.startswith("mvAppItemType::mvPlot"):
        return True
    if itype.endswith("Series"):
        return True
    if "Theme" in itype or "Handler" in itype:
        return True
    return False


def item_children(item) -> list:
    import dearpygui.dearpygui as dpg

    try:
        if not dpg.does_item_exist(item):
            return []
        children = dpg.get_item_children(item)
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


def node_font_tag(zoom: float) -> str | None:
    import dearpygui.dearpygui as dpg

    size = max(8, int(round(16 * zoom)))
    tag = f"font_node_{size}"
    if dpg.does_item_exist(tag):
        return tag
    return "font_body" if dpg.does_item_exist("font_body") else None


def bind_font_tree(item, font) -> None:
    import dearpygui.dearpygui as dpg

    if not item or not dpg.does_item_exist(item):
        return
    try:
        itype = dpg.get_item_type(item) or ""
    except Exception:
        return
    if skips_font_bind(itype):
        return
    try:
        dpg.bind_item_font(item, font)
    except Exception:
        pass
    if itype not in _FONT_CONTAINERS:
        return
    for child in item_children(item):
        bind_font_tree(child, font)
