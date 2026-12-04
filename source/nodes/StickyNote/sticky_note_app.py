"""StickyNote view: one yellow square whose text wraps and shrinks to fit."""

from __future__ import annotations

from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts.runner import protocol as rp
from samdesk_ui import layout
from samdesk_ui.cables import current_graph, member_id_from_node
from samdesk_ui.runner_view import current_link, describe_reply

from sticky_note_text import NOTE_PAD, fit_text

PARAM_TEXT = "TEXT"

NOTE_W = layout.W_XS
NOTE_H = layout.W_XS
DEFAULT_WIDTH = NOTE_W + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = NOTE_H + 2 * layout.NODE_PADDING[1]

COLOR_STICKY = (253, 226, 124, 255)
COLOR_STICKY_EDGE = (212, 178, 58, 255)
COLOR_NOTE_TEXT = (46, 42, 30, 255)
COLOR_ACCENT = (44, 110, 210, 255)

_LIVE: dict[str, "StickyNoteNode"] = {}


class StickyNoteNode:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        values = dict(parameters or {})
        self._text = str(values.get(PARAM_TEXT, ""))
        self._root_tag = "StickyNote"
        self._layout = layout.LayoutScope()
        self._editing = False
        self._view_zoom = 1.0
        self._link = current_link()
        self._committed = {PARAM_TEXT: self._text}
        self._handlers: Optional[str] = None

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def parameters(self) -> dict[str, str]:
        return {PARAM_TEXT: self._text}

    def _redraw(self) -> None:
        face = self._tag("face")
        if not dpg.does_item_exist(face):
            return
        dpg.delete_item(face, children_only=True)
        w = float(NOTE_W) * (self._view_zoom or 1.0)
        h = float(NOTE_H) * (self._view_zoom or 1.0)
        highlight = self._editing
        dpg.draw_rectangle(
            (0, 0),
            (w, h),
            parent=face,
            fill=COLOR_STICKY,
            color=COLOR_ACCENT if highlight else COLOR_STICKY_EDGE,
            thickness=2.0 if highlight else 1.0,
        )
        if not self._text.strip():
            return
        size, lines = fit_text(self._text, NOTE_W, NOTE_H)
        drawn = size * (self._view_zoom or 1.0)
        if drawn < 5.0:
            return
        pad = NOTE_PAD * (self._view_zoom or 1.0)
        for row, line in enumerate(lines):
            dpg.draw_text(
                (pad, pad + row * drawn * 1.15),
                line,
                parent=face,
                size=drawn,
                color=COLOR_NOTE_TEXT,
            )

    def _begin_edit(self) -> None:
        self._editing = True
        edit = self._tag("edit")
        if dpg.does_item_exist(edit):
            dpg.set_value(edit, self._text)
            dpg.configure_item(edit, show=True)
            dpg.focus_item(edit)
        self._redraw()

    def _end_edit(self) -> None:
        if not self._editing:
            return
        self._editing = False
        edit = self._tag("edit")
        if dpg.does_item_exist(edit):
            dpg.configure_item(edit, show=False)
        self._redraw()
        self._commit()

    def _commit(self) -> None:
        link = self._link
        if link is None or link.closed:
            return
        values = self.parameters()
        if values == self._committed:
            return
        member_id = member_id_from_node(self._root_tag)
        if not member_id:
            return
        self._committed = dict(values)

        def replied(reply: rp.Reply) -> None:
            if not reply.ok:
                link.say(describe_reply("StickyNote text", reply))

        link.design(
            rp.design_set_parameters(link.graph, member_id, values, sender="canvas"),
            replied,
        )

    def _on_edit_changed(self, _sender=None, app_data=None, _user_data=None) -> None:
        if not self._editing:
            return
        self._text = str(app_data if app_data is not None else "")
        self._redraw()

    def _face_hovered(self) -> bool:
        tag = self._tag("face")
        return dpg.does_item_exist(tag) and dpg.is_item_hovered(tag)

    def _on_double_click(self, _sender=None, _app_data=None, _user_data=None) -> None:
        if self._face_hovered():
            self._begin_edit()

    def _on_click_outside(self, _sender=None, _app_data=None, _user_data=None) -> None:
        if not self._editing:
            return
        edit = self._tag("edit")
        if dpg.does_item_exist(edit) and dpg.is_item_hovered(edit):
            return
        self._end_edit()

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
        with self._layout, dpg.node_attribute(
            parent=parent, attribute_type=dpg.mvNode_Attr_Static
        ) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            host = self._tag("host")
            with dpg.group(parent=body, tag=host):
                layout.text_input(
                    host,
                    self._tag("edit"),
                    layout.W_XS,
                    tooltip="note text while editing",
                    callback=self._on_edit_changed,
                    show=False,
                )
                dpg.add_drawlist(
                    parent=host,
                    width=NOTE_W,
                    height=NOTE_H,
                    tag=self._tag("face"),
                )
                self._layout.record(self._tag("face"), NOTE_W, NOTE_H)

        self._handlers = self._tag("handlers")
        dpg.add_handler_registry(tag=self._handlers)
        dpg.add_mouse_double_click_handler(
            button=dpg.mvMouseButton_Left,
            parent=self._handlers,
            callback=self._on_double_click,
        )
        dpg.add_mouse_click_handler(
            button=dpg.mvMouseButton_Left,
            parent=self._handlers,
            callback=self._on_click_outside,
        )

        dpg.set_item_user_data(parent, self.attach())
        _LIVE[tag_prefix] = self
        self._redraw()

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def _apply_zoom(self, zoom: float) -> None:
        self._view_zoom = float(zoom) or 1.0
        self._layout.apply_zoom(zoom)
        self._redraw()

    def attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            bus.attach(
                key,
                apply_zoom=self._apply_zoom,
                zoomable=self.zoomable_items(),
            )

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def shutdown(self) -> None:
        if self._handlers and dpg.does_item_exist(self._handlers):
            try:
                dpg.delete_item(self._handlers)
            except Exception:
                pass
        self._handlers = None
        _LIVE.pop(self._root_tag, None)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    StickyNoteNode(parameters).build_ui(
        parent, tag_prefix=tag_prefix, width=width, height=height
    )


def read_parameters(tag_prefix: str) -> dict[str, str]:
    instance = _LIVE.get(tag_prefix)
    return instance.parameters() if instance is not None else {}


def preview_fixtures(state: str) -> Optional[dict]:
    if state == "empty":
        return {}
    if state == "short":
        return {"parameters": {PARAM_TEXT: "ship it"}}
    if state == "long":
        return {"parameters": {PARAM_TEXT: "remember " * 24}}
    return None