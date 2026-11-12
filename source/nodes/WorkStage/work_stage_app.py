"""Work stage — who, what, when, and why leave as a package for a factory.

The rows read when, model, and ticket. Each row keeps the card's measure
and a hover tooltip, with no button face, no hover highlight, and no click.
Who arrives on MODEL. The WHEN cable is the clock; the package field stays ``now``.
What and why arrive together on WHATWHY: the repo and the request
Ticket Dispatcher and Merge Resolver publish. The stage has no git sink. WHERE
names the factory, which is the computer the files are edited on. That
factory receives the whole package.
"""

from __future__ import annotations

import threading
from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import layout, redis_connect, resolve_redis_url
from samdesk_contracts.cables import (
    add_model_pin,
    add_whatwhy_pin,
    add_where_pin,
    add_when_pin,
    connected_addressed_sinks,
    connected_model,
    current_graph,
    member_id_from_node,
)
from samdesk_contracts.chrome import GATE, PAPER, costume_for
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.signal import FieldInbox

WHEN_NOW = "now"

# Face words. The package fields stay who / what / when / where / why.
FACE_ROWS = (
    ("when", "when", "a pulse starts the stage"),
    ("model", "model", "model on the cable"),
    ("ticket", "ticket", "request and repo"),
)

# Fallback before a font is loaded. build_ui measures the live face.
DEFAULT_WIDTH = layout.label_control_width(11 * 9) + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = 3 * layout.ROW_H + 2 * layout.ITEM_SPACING[1] + 2 * layout.NODE_PADDING[1]

_LIVE: dict[str, "WorkStage"] = {}
_CLEAR = (0, 0, 0, 0)


def face_width() -> int:
    """Row width. The longest whole line, not the 160px token."""
    costume = costume_for("work_stage")
    return layout.snug_face_width(
        [label for _suffix, label, _tip in FACE_ROWS],
        title=costume.title,
        caption=costume.caption,
    )


def assemble_package(
    fields: Mapping[str, Any],
    *,
    who: str,
    where: str,
    graphtype: str,
) -> dict[str, Any]:
    """The factory package: who, what, when, where, and why.

    What and why arrive together on the whatwhy cable. The repo is the
    hash's ``what`` or ``repo_url``. ``model`` is copied from who so a
    factory launch reads the same string. An empty who does not invent a
    model.
    """
    payload = {key: value for key, value in dict(fields).items() if key != "model"}
    why = str(payload.get("why") or payload.get("instructions") or "")
    repo = str(payload.get("what") or payload.get("repo_url") or "").strip()
    place = (where or graphtype or "").strip()
    payload["who"] = str(who or "").strip()
    payload["what"] = repo
    payload["when"] = WHEN_NOW
    payload["where"] = place
    payload["why"] = why
    if repo:
        payload["repo_url"] = repo
    payload["instructions"] = why
    if payload["who"]:
        payload["model"] = payload["who"]
    if graphtype:
        payload["graphtype"] = graphtype
    return payload


class WorkStage:
    def __init__(self) -> None:
        self._root_tag = "primary"
        self._member_id = ""
        self._layout = layout.LayoutScope()
        self._redis = None
        self._inbox: Optional[FieldInbox] = None
        self._stop = threading.Event()
        self._listening = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._flash = 0.0
        self._idle_theme = None
        self._hot_theme = None
        self.redis_url = resolve_redis_url()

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
        self._member_id = member_id_from_node(tag_prefix)
        _ = parent, width, height
        self._idle_theme = self._flat_theme(PAPER)
        self._hot_theme = self._flat_theme(GATE)

        pins = (
            add_when_pin(
                tag_prefix,
                role="in",
                node="work_stage",
                on_pulse=self.stamp,
                caption="",
            ),
            add_model_pin(tag_prefix, role="in", node="work_stage", caption=""),
            add_whatwhy_pin(tag_prefix, role="in", node="work_stage", caption=""),
        )
        where_pin = add_where_pin(tag_prefix, role="out", node="work_stage", caption="")
        for pin in (*pins, where_pin):
            for spacer in dpg.get_item_children(pin, 1) or ():
                dpg.configure_item(spacer, show=False)
        layout.tooltip(where_pin, "where")

        face_w = face_width()
        with self._layout:
            for pin, (suffix, label, tip) in zip(pins, FACE_ROWS, strict=True):
                tag = self._tag(suffix)
                layout.button(pin, tag, label, face_w, scope=self._layout)
                layout.mark_label_width(tag)
                with dpg.tooltip(parent=tag, tag=f"{tag}::tip"):
                    dpg.add_text(tip, wrap=layout.W_XL, tag=f"{tag}::tip_text")
                dpg.bind_item_theme(tag, self._idle_theme)
        dpg.set_item_user_data(parent, self.attach())
        self._start()
        _LIVE[tag_prefix] = self

    def _flat_theme(self, text):
        """Label row. Same slot as a button, with no face and no hover plate."""
        with dpg.theme() as theme:
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, _CLEAR)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, _CLEAR)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, _CLEAR)
                dpg.add_theme_color(dpg.mvThemeCol_Text, text)
                dpg.add_theme_color(dpg.mvThemeCol_Border, _CLEAR)
                dpg.add_theme_color(dpg.mvThemeCol_NavHighlight, _CLEAR)
                dpg.add_theme_style(dpg.mvStyleVar_FrameBorderSize, 0)
        return theme

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            bus.attach(
                key,
                evaluate=self.evaluate,
                apply_zoom=self._layout.apply_zoom,
                zoomable=self.zoomable_items(),
            )
            bind = getattr(bus, "bind_when", None)
            if callable(bind):
                bind(f"{key}::when.in", self.stamp)

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def evaluate(self, dt: float) -> None:
        self._flash = max(0.0, self._flash - dt / 0.16)
        self._paint()
        who = connected_model(self._root_tag)
        self._set_tip("model", who or "model on the cable")

    def stamp(self) -> None:
        """WHEN arrival. The package field stays now."""
        self._flash = 1.0
        self._paint()

    def _set_tip(self, suffix: str, text: str) -> None:
        tip_tag = f"{self._tag(suffix)}::tip_text"
        if dpg.does_item_exist(tip_tag) and dpg.get_value(tip_tag) != text:
            dpg.set_value(tip_tag, text)

    def _paint(self) -> None:
        tag = self._tag("when")
        theme = self._hot_theme if self._flash > 0.12 else self._idle_theme
        if theme is not None and dpg.does_item_exist(tag):
            dpg.bind_item_theme(tag, theme)

    def _start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._listen, name="work-stage", daemon=True)
        self._thread.start()

    def _connect(self) -> None:
        try:
            client = redis_connect(self.redis_url, socket_connect_timeout=2)
            client.ping()
            self._redis = client
        except Exception:  # noqa: BLE001
            self._redis = None

    def _listen(self) -> None:
        try:
            self._connect()
            if self._redis is None or not self._member_id:
                return
            inbox = FieldInbox(self._redis, work_wire.work_channel(self._member_id))
            inbox.listen()
            self._inbox = inbox
            self._listening.set()
            while not self._stop.is_set():
                for fields in inbox.drain(timeout=0.2):
                    key = str(fields.get("key") or "")
                    if key:
                        self._forward(key)
        except Exception:  # noqa: BLE001
            return

    def ensure_listen(self, timeout: float = 3.0) -> bool:
        return self._listening.wait(timeout)

    def _forward(self, key: str) -> None:
        if self._redis is None:
            return
        try:
            fields = work_wire.load_work(self._redis, key)
        except ValueError:
            return
        if str(fields.get("sink_id") or "") != self._member_id:
            return
        sinks = connected_addressed_sinks(self._root_tag, "where")
        if not sinks:
            return
        who = connected_model(self._root_tag)
        first, *rest = sinks
        payload = assemble_package(
            fields,
            who=who,
            where=str(first.get("graphtype") or ""),
            graphtype=str(first.get("graphtype") or ""),
        )
        if fields.get("order_id"):
            payload["order_id"] = fields["order_id"]
        work_wire.dispatch_work(self._redis, first["sink_id"], payload)
        for sink in rest:
            extra = dict(payload)
            extra.pop("order_id", None)
            extra["where"] = str(sink.get("graphtype") or "")
            extra["graphtype"] = str(sink.get("graphtype") or "")
            work_wire.dispatch_work(self._redis, sink["sink_id"], extra)
        self._flash = 1.0

    def shutdown(self) -> None:
        self._stop.set()
        inbox = self._inbox
        self._inbox = None
        if inbox is not None:
            inbox.close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        for theme in (self._idle_theme, self._hot_theme):
            if theme is not None and dpg.does_item_exist(theme):
                dpg.delete_item(theme)
        self._idle_theme = None
        self._hot_theme = None
        _LIVE.pop(self._root_tag, None)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    _ = parameters
    WorkStage().build_ui(parent, tag_prefix=tag_prefix, width=width, height=height)


def stamp(tag_prefix: str) -> None:
    """STAMP. A when cable arrived. The package field stays now."""
    node = _LIVE.get(tag_prefix)
    if node is not None:
        node.stamp()


def ensure_listen(tag_prefix: str, timeout: float = 3.0) -> bool:
    """Block until this stage is subscribed to its WHATWHY channel."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.ensure_listen(timeout)
