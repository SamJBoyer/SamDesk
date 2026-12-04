"""Sticky Note view: one yellow square. The text lives in ``sticky_note_model``.

Typing updates the ``NOTE`` parameter. Long lines wrap inside the square, and
the type shrinks until the wrapped block fits, so a longer note stays on the
paper. The canvas zoom font is rebound here: zoom binds one size to the whole
node, and this face needs its own.
"""

from __future__ import annotations

import math
import os
from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts.chrome import STICKY, STICKY_EDGE, STICKY_INK
from samdesk_ui import layout
from samdesk_ui.hosted_model import ModelView
from samdesk_ui.zoom import floor_style, snap_style

from sticky_note_fit import choose_font_size
from sticky_note_model import PARAM_NOTE, StickyNoteModel
from sticky_note_wrap import enable_word_wrap

NOTE = layout.W_M
DEFAULT_WIDTH = NOTE + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = NOTE + 2 * layout.NODE_PADDING[1]

# Room past the frame padding so the last line does not open a scrollbar.
_SLACK = 6.0

_FONT_FILES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
)
_FONT_TRIED: set[int] = set()
_LIVE: dict[str, "StickyNote"] = {}


def _font_file() -> Optional[str]:
    for path in _FONT_FILES:
        if os.path.isfile(path):
            return path
    return None


def ensure_font(size: int) -> Optional[str]:
    """``font_node_<size>``, creating it when the canvas has not registered it yet."""
    size = max(1, int(size))
    tag = f"font_node_{size}"
    if dpg.does_item_exist(tag):
        return tag
    if size not in _FONT_TRIED and dpg.does_item_exist("font_registry"):
        _FONT_TRIED.add(size)
        path = _font_file()
        if path:
            try:
                dpg.add_font(path, size, parent="font_registry", tag=tag)
            except Exception:
                pass
            if dpg.does_item_exist(tag):
                return tag
    for px in range(size, 0, -1):
        fallback = f"font_node_{px}"
        if dpg.does_item_exist(fallback):
            return fallback
    if dpg.does_item_exist("font_body"):
        return "font_body"
    return None


def _field_hot(tag: str) -> bool:
    """True while the square has the key, so a redraw does not move the caret."""
    if not dpg.does_item_exist(tag):
        return False
    try:
        if dpg.is_item_focused(tag) or dpg.is_item_active(tag):
            return True
    except Exception:
        pass
    try:
        focused = dpg.get_focused_item()
    except Exception:
        return False
    if focused in (None, 0, ""):
        return False
    if focused == tag:
        return True
    try:
        return int(focused) == int(dpg.get_alias_id(tag))
    except (TypeError, ValueError):
        return False


class StickyNote(ModelView):
    model_class = StickyNoteModel

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        self._zoom = 1.0
        self._font_px = 16
        self._fit_key: Optional[tuple] = None
        self._wrap_on = False
        self._theme: int | str | None = None
        self._published = str((parameters or {}).get(PARAM_NOTE, "") or "")

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        self._root_tag = tag_prefix
        _ = width, height
        text = self._note()
        self._published = text
        self._theme = self._paper_theme()

        with self._layout, dpg.node_attribute(
            parent=parent, attribute_type=dpg.mvNode_Attr_Static
        ) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            dpg.add_input_text(
                parent=body,
                tag=self._tag("note"),
                multiline=True,
                width=NOTE,
                height=NOTE,
                default_value=text,
                on_enter=True,
                no_horizontal_scroll=True,
            )
            self._layout.record(self._tag("note"), NOTE, NOTE)
            layout.tooltip(self._tag("note"), "note on the graph")
            dpg.bind_item_theme(self._tag("note"), self._theme)
            self._layout.record_painter(self._after_zoom)

        self._wrap_on = enable_word_wrap(self._tag("note"))
        self._fit()
        _LIVE[tag_prefix] = self
        dpg.set_item_user_data(parent, self.attach())

    def _paper_theme(self):
        with dpg.theme() as theme:
            with dpg.theme_component(dpg.mvInputText):
                dpg.add_theme_color(dpg.mvThemeCol_FrameBg, STICKY)
                dpg.add_theme_color(dpg.mvThemeCol_FrameBgHovered, STICKY)
                dpg.add_theme_color(dpg.mvThemeCol_FrameBgActive, STICKY)
                dpg.add_theme_color(dpg.mvThemeCol_Text, STICKY_INK)
                dpg.add_theme_color(dpg.mvThemeCol_TextDisabled, STICKY_INK)
                dpg.add_theme_color(dpg.mvThemeCol_Border, STICKY)
                dpg.add_theme_color(dpg.mvThemeCol_TextSelectedBg, STICKY_EDGE)
                dpg.add_theme_color(dpg.mvThemeCol_ScrollbarBg, STICKY)
                dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrab, STICKY_EDGE)
                dpg.add_theme_style(dpg.mvStyleVar_FrameBorderSize, 0)
        return theme

    def _apply_zoom(self, zoom: float) -> None:
        self._zoom = float(zoom) if zoom else 1.0
        self._fit_key = None
        self._layout.apply_zoom(self._zoom)

    def _after_zoom(self, zoom: float) -> None:
        self._zoom = float(zoom) if zoom else 1.0
        self._fit()

    def render(self, state: dict[str, Any]) -> None:
        if "text" not in state:
            self._fit()
            return
        text = "" if state["text"] is None else str(state["text"])
        tag = self._tag("note")
        if dpg.does_item_exist(tag) and not _field_hot(tag) and self._field() != text:
            dpg.set_value(tag, text)
            self._published = text
        self._fit()

    def frame(self, dt: float) -> None:
        _ = dt
        if not self._wrap_on:
            self._wrap_on = enable_word_wrap(self._tag("note"))
            if self._wrap_on:
                self._fit_key = None
        self._publish()
        self._fit()

    def content_box(self) -> tuple[float, float]:
        """The area inside the field where glyphs are drawn, in pixels."""
        tag = self._tag("note")
        width, height = float(NOTE), float(NOTE)
        if dpg.does_item_exist(tag):
            cfg = dpg.get_item_configuration(tag)
            width = float(cfg.get("width") or width)
            height = float(cfg.get("height") or height)
        zoom = self._zoom or 1.0
        pad_x = snap_style(layout.FRAME_PADDING[0] * zoom, layout.FRAME_PADDING[0])
        pad_y = floor_style(layout.FRAME_PADDING[1] * zoom)
        slack = max(4.0, round(_SLACK * zoom))
        return (
            max(8.0, width - 2 * pad_x - slack),
            max(8.0, height - 2 * pad_y - slack),
        )

    def _note(self) -> str:
        state = self.state()
        if "text" in state:
            return "" if state["text"] is None else str(state["text"])
        return str(self.hosted.parameters().get(PARAM_NOTE, "") or "")

    def _field(self) -> str:
        tag = self._tag("note")
        if not dpg.does_item_exist(tag):
            return self._note()
        value = dpg.get_value(tag)
        return "" if value is None else str(value)

    def _publish(self) -> None:
        text = self._field()
        if text == self._published:
            return
        self.hosted.set_parameters({PARAM_NOTE: text})
        self._published = text

    def _measure(self, text: str, size: int, wrap_width: float) -> tuple[float, float]:
        font = ensure_font(size)
        if font != f"font_node_{int(size)}":
            return wrap_width + 1.0, 1.0e6
        sample = text if text else " "
        if self._wrap_on:
            width, height = dpg.get_text_size(
                sample, wrap_width=max(1.0, wrap_width), font=font
            )
            block_w, block_h = float(width), float(height)
        else:
            block_w = 0.0
            block_h = 0.0
            for line in sample.split("\n"):
                piece = line if line else " "
                width, height = dpg.get_text_size(piece, font=font)
                block_w = max(block_w, float(width))
                block_h += float(height)
        widest = 0.0
        for token in sample.replace("\n", " ").split(" "):
            if not token:
                continue
            word_w, _word_h = dpg.get_text_size(token, font=font)
            widest = max(widest, float(word_w))
        return max(block_w, widest), block_h

    def _fit(self) -> None:
        tag = self._tag("note")
        if not dpg.does_item_exist(tag):
            return
        text = self._field()
        inner_w, inner_h = self.content_box()
        key = (text, round(inner_w), round(inner_h), round(self._zoom, 3), self._wrap_on)
        if key != self._fit_key:
            base = max(6, math.floor(16 * (self._zoom or 1.0)))
            self._font_px = choose_font_size(text, inner_w, inner_h, base, self._measure)
            self._fit_key = key
        font = ensure_font(self._font_px)
        if font:
            dpg.bind_item_font(tag, font)

    def shutdown(self) -> None:
        theme = self._theme
        self._theme = None
        if theme is not None:
            try:
                if dpg.does_item_exist(theme):
                    dpg.delete_item(theme)
            except Exception:
                pass
        _LIVE.pop(self._root_tag, None)
        super().shutdown()


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    StickyNote(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def read_parameters(tag_prefix: str) -> dict[str, str]:
    """The text in the square, including an edit from this frame."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    node._publish()
    return node.hosted.parameters()


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply."""
    if state == "empty":
        return {}
    notes = {
        "one": "label the gate",
        "many": "intake on the left\nstage in the middle\nfactory on the right",
        "long": " ".join(["The gate on the left feeds the stage."] * 40),
    }
    note = notes.get(state)
    if note is None:
        return None
    return {"parameters": {PARAM_NOTE: note}}
