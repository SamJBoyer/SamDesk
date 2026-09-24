"""Vision board: colored stickies grouped into named frames.

The pulsing lamp is the selection. Note and frame act on it; hue cycles a
pulsing sticky; cut removes a pulsing sticky or frame.
"""

from __future__ import annotations

import math
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from megadesk_contracts import layout
from megadesk_contracts.cables import current_graph
from megadesk_contracts.chrome import (
    COLOR,
    GATE,
    MUTED,
    SIGNAL,
    costume_for,
    mix_rgba,
    scale_rgb,
)
from megadesk_contracts.parameters import coerce_parameters
from megadesk_contracts.zoom import scaled_size

from vision_board import COLORS, Board, dump_board, load_board

DEFAULT_WIDTH = 340
DEFAULT_HEIGHT = 160

_LIVE: dict[str, "VisionBoard"] = {}


def _papers() -> dict[str, tuple[int, int, int, int]]:
    warm = costume_for("vision_board").hover_color
    return {
        "teal": scale_rgb(SIGNAL, 0.55),
        "magenta": scale_rgb(COLOR, 0.62),
        "amber": scale_rgb(GATE, 0.62),
        "board": scale_rgb(warm, 0.9),
    }


class VisionBoard:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        self.board = load_board(coerce_parameters(parameters))
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._row_scope = layout.LayoutScope()
        self._papers = _papers()
        self._selected: Optional[tuple[str, str]] = None
        self._zoom = 1.0
        self._clock = 0.0

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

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
        if not dpg.does_item_exist(self._tag("row_handlers")):
            with dpg.item_handler_registry(tag=self._tag("row_handlers")):
                dpg.add_item_clicked_handler(callback=self._on_row_clicked)

        with self._layout, dpg.node_attribute(
            parent=parent, attribute_type=dpg.mvNode_Attr_Static
        ) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            layout.list_row(
                body,
                self._tag("add_row"),
                [
                    (
                        "button",
                        layout.W_S,
                        self._tag("note_btn"),
                        {
                            "label": "note",
                            "callback": self._on_add_note,
                            "tooltip": "add a sticky beside the pulsing row",
                        },
                    ),
                    (
                        "button",
                        layout.FLEX,
                        self._tag("frame_btn"),
                        {
                            "label": "frame",
                            "callback": self._on_add_frame,
                            "tooltip": "add a named frame",
                        },
                    ),
                ],
            )
            layout.list_row(
                body,
                self._tag("edit_row"),
                [
                    (
                        "button",
                        layout.W_S,
                        self._tag("hue_btn"),
                        {
                            "label": "hue",
                            "callback": self._on_hue,
                            "tooltip": "cycle the pulsing sticky through teal, magenta, amber, and board",
                        },
                    ),
                    (
                        "button",
                        layout.FLEX,
                        self._tag("cut_btn"),
                        {
                            "label": "cut",
                            "callback": self._on_cut,
                            "tooltip": "remove the pulsing sticky, or the pulsing frame and keep its stickies",
                        },
                    ),
                ],
            )
            layout.list_well(body, self._tag("board"), 1, scope=layout.LayoutScope())

        self._rebuild()
        _LIVE[tag_prefix] = self
        dpg.set_item_user_data(parent, self.attach())

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items() + self._row_scope.zoomable_items()

    def attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            self._zoom = float(getattr(bus, "zoom", 1.0) or 1.0)
            bus.attach(
                key,
                evaluate=self.evaluate,
                apply_zoom=self._apply_zoom,
                zoomable=self.zoomable_items(),
            )
            if self._zoom != 1.0:
                self._apply_zoom(self._zoom)

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def evaluate(self, dt: float) -> None:
        self._clock += float(dt)
        if dpg.does_item_exist(self._root_tag):
            self._paint_lamps()

    def shutdown(self) -> None:
        registry = self._tag("row_handlers")
        if dpg.does_item_exist(registry):
            dpg.delete_item(registry)
        _LIVE.pop(self._root_tag, None)

    def parameters(self) -> dict[str, str]:
        self._sync_from_widgets()
        return dump_board(self.board)

    def list_notes(self) -> list[dict[str, str]]:
        self._sync_from_widgets()
        return [note.as_dict() for note in self.board.notes]

    def list_frames(self) -> list[dict[str, str]]:
        self._sync_from_widgets()
        return [frame.as_dict() for frame in self.board.frames]

    def add_note(self, text: str = "", frame: str = "") -> str:
        note = self.board.add_note(text, frame=frame)
        self._selected = ("note", note.id)
        self._rebuild()
        return note.id

    def add_frame(self, name: str = "") -> str:
        frame = self.board.add_frame(name)
        self._selected = ("frame", frame.id)
        self._rebuild()
        return frame.id

    def set_note(self, note_id: str, text: str) -> None:
        if not self.board.set_text(note_id, text):
            return
        tag = self._tag(f"note_text_{note_id}")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, text)
        self._selected = ("note", note_id)
        self._paint_lamps()

    def set_frame(self, frame_id: str, name: str) -> None:
        if not self.board.set_frame_name(frame_id, name):
            return
        tag = self._tag(f"frame_text_{frame_id}")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, name)
        self._selected = ("frame", frame_id)
        self._paint_lamps()

    def cycle_note(self, note_id: str) -> str:
        color = self.board.cycle(note_id)
        if not color:
            return ""
        self._selected = ("note", note_id)
        self._paint_lamps()
        return color

    def remove_note(self, note_id: str) -> None:
        if not self.board.remove_note(note_id):
            return
        if self._selected == ("note", note_id):
            self._selected = None
        self._rebuild()

    def remove_frame(self, frame_id: str) -> None:
        if not self.board.remove_frame(frame_id):
            return
        if self._selected == ("frame", frame_id):
            self._selected = None
        self._rebuild()

    def _on_add_note(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.add_note(frame=self._selected_frame())

    def _on_add_frame(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.add_frame()

    def _on_hue(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        if self._selected and self._selected[0] == "note":
            self.cycle_note(self._selected[1])

    def _on_cut(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        if self._selected is None:
            return
        kind, ident = self._selected
        if kind == "note":
            self.remove_note(ident)
        else:
            self.remove_frame(ident)

    def _on_text(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender
        if not isinstance(user_data, tuple) or len(user_data) != 2:
            return
        kind, ident = str(user_data[0]), str(user_data[1])
        text = str(app_data or "")
        if kind == "note":
            self.board.set_text(ident, text)
        else:
            self.board.set_frame_name(ident, text)
        self._selected = (kind, ident)
        self._paint_lamps()

    def _on_row_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        _ = user_data
        for candidate in (app_data, sender):
            if not candidate or not dpg.does_item_exist(candidate):
                continue
            data = dpg.get_item_user_data(candidate)
            if isinstance(data, tuple) and len(data) == 2:
                self._selected = (str(data[0]), str(data[1]))
                self._paint_lamps()
                return

    def _selected_frame(self) -> str:
        if self._selected is None:
            return ""
        kind, ident = self._selected
        if kind == "frame":
            return ident
        note = self.board.note(ident)
        return note.frame if note is not None else ""

    def _sync_from_widgets(self) -> None:
        for note in self.board.notes:
            tag = self._tag(f"note_text_{note.id}")
            if dpg.does_item_exist(tag):
                note.text = str(dpg.get_value(tag) or "")
        for frame in self.board.frames:
            tag = self._tag(f"frame_text_{frame.id}")
            if dpg.does_item_exist(tag):
                frame.name = str(dpg.get_value(tag) or "")

    def _rebuild(self) -> None:
        self._sync_from_widgets()
        well = self._tag("board")
        if dpg.does_item_exist(well):
            dpg.delete_item(well, children_only=True)
        self._row_scope = layout.LayoutScope()
        rows = self.board.rows()
        if self._selected not in rows:
            self._selected = rows[0] if rows else None
        if not rows:
            layout.status_line(
                well,
                self._tag("empty"),
                "clear",
                tooltip="nothing on the board",
            )
        else:
            for kind, ident in rows:
                self._build_row(well, kind, ident)
        if self._zoom != 1.0:
            self._row_scope.apply_zoom(self._zoom)
        self._fit_well()
        self._paint_lamps()

    def _build_row(self, well: str, kind: str, ident: str) -> None:
        if kind == "note":
            note = self.board.note(ident)
            if note is None:
                return
            text = note.text
            hint = "note"
            tip = "sticky text"
            lamp_tip = "sticky color"
            base = self._papers.get(note.color, self._papers[COLORS[0]])
        else:
            frame = self.board.frame(ident)
            if frame is None:
                return
            text = frame.name
            hint = "frame"
            tip = "frame name"
            lamp_tip = "frame"
            base = MUTED
        row = self._tag(f"{kind}_row_{ident}")
        lamp = self._tag(f"{kind}_lamp_{ident}")
        dot = self._tag(f"{kind}_dot_{ident}")
        field = self._tag(f"{kind}_text_{ident}")
        layout.list_row(
            well,
            row,
            [
                (
                    "lamp",
                    layout.LAMP,
                    lamp,
                    {"dot": dot, "color": base, "tooltip": lamp_tip},
                ),
                (
                    "input",
                    layout.FLEX,
                    field,
                    {
                        "default_value": text,
                        "hint": hint,
                        "callback": self._on_text,
                        "user_data": (kind, ident),
                        "tooltip": tip,
                    },
                ),
            ],
            scope=self._row_scope,
        )
        if dpg.does_item_exist(self._tag("row_handlers")):
            dpg.bind_item_handler_registry(field, self._tag("row_handlers"))

    def _fit_well(self) -> None:
        tag = self._tag("board")
        if not dpg.does_item_exist(tag):
            return
        rows = max(1, len(self.board.rows()))
        dpg.configure_item(
            tag,
            width=scaled_size(layout.W_XL, self._zoom),
            height=scaled_size(layout.well_height(rows), self._zoom),
            no_scrollbar=True,
        )

    def _apply_zoom(self, zoom: float) -> None:
        self._zoom = float(zoom)
        self._layout.apply_zoom(self._zoom)
        self._row_scope.apply_zoom(self._zoom)
        self._fit_well()

    def _lamp_color(self, kind: str, ident: str) -> tuple[int, int, int, int]:
        if kind == "note":
            note = self.board.note(ident)
            base = self._papers.get(note.color, MUTED) if note is not None else MUTED
        else:
            base = MUTED
        if self._selected != (kind, ident):
            return base
        wave = 0.5 + 0.5 * math.sin(self._clock * 2.4)
        return mix_rgba(base, scale_rgb(base, 1.65), 0.2 + 0.65 * wave)

    def _paint_lamps(self) -> None:
        for kind, ident in self.board.rows():
            dot = self._tag(f"{kind}_dot_{ident}")
            if not dpg.does_item_exist(dot):
                continue
            color = self._lamp_color(kind, ident)
            dpg.configure_item(dot, fill=color, color=color)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    VisionBoard(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def _hosted(tag_prefix: str) -> Optional[VisionBoard]:
    return _LIVE.get(tag_prefix)


def list_notes(tag_prefix: str) -> list[dict[str, str]]:
    """LIST_NOTES. Stickies on the hosted board. Empty when nothing is hosted."""
    node = _hosted(tag_prefix)
    return [] if node is None else node.list_notes()


def add_note(tag_prefix: str, text: str = "", frame: str = "") -> str:
    """ADD_NOTE. Add a sticky, optionally on a frame from LIST_FRAMES. Returns its id."""
    node = _hosted(tag_prefix)
    return "" if node is None else node.add_note(text, frame=frame)


def set_note(tag_prefix: str, note_id: str, text: str) -> None:
    """SET_NOTE. Replace one sticky's text."""
    node = _hosted(tag_prefix)
    if node is not None:
        node.set_note(note_id, text)


def remove_note(tag_prefix: str, note_id: str) -> None:
    """REMOVE_NOTE. Remove one sticky."""
    node = _hosted(tag_prefix)
    if node is not None:
        node.remove_note(note_id)


def cycle_note(tag_prefix: str, note_id: str) -> str:
    """CYCLE_NOTE. Next paper for one sticky. Empty when it is not on the board."""
    node = _hosted(tag_prefix)
    return "" if node is None else node.cycle_note(note_id)


def list_frames(tag_prefix: str) -> list[dict[str, str]]:
    """LIST_FRAMES. Frames on the hosted board. Empty when nothing is hosted."""
    node = _hosted(tag_prefix)
    return [] if node is None else node.list_frames()


def add_frame(tag_prefix: str, name: str = "") -> str:
    """ADD_FRAME. Add a named frame. Returns its id."""
    node = _hosted(tag_prefix)
    return "" if node is None else node.add_frame(name)


def set_frame(tag_prefix: str, frame_id: str, name: str) -> None:
    """SET_FRAME. Rename one frame."""
    node = _hosted(tag_prefix)
    if node is not None:
        node.set_frame(frame_id, name)


def remove_frame(tag_prefix: str, frame_id: str) -> None:
    """REMOVE_FRAME. Remove one frame. Its stickies stay, ungrouped."""
    node = _hosted(tag_prefix)
    if node is not None:
        node.remove_frame(frame_id)


def read_parameters(tag_prefix: str) -> dict[str, str]:
    node = _hosted(tag_prefix)
    if node is None:
        return {}
    return node.parameters()


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply."""
    board = Board()
    if state == "empty":
        return {}
    if state == "one":
        board.add_note("ship it", color="teal")
    elif state == "many":
        frame = board.add_frame("launch")
        board.add_note("ship it", color="teal", frame=frame.id)
        board.add_note("quiet chrome", color="amber", frame=frame.id)
    elif state == "long":
        board.add_note(
            "keep the whole sentence even when the field is short " * 3,
            color="magenta",
        )
    else:
        return None
    return {"parameters": dump_board(board)}
