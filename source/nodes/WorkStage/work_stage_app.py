"""Work stage — who, what, when, and why leave as a package for a factory.

Who arrives on MODEL, what on GIT, when on WILDCARD (always ``now``), and why
on the cable WorkDispatcher and MergeManager publish. WHERE names the factory,
which is the computer the files are edited on. That factory receives the
whole package.
"""

from __future__ import annotations

import threading
from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import layout, redis_connect, resolve_redis_url
from samdesk_contracts.cables import (
    add_git_pin,
    add_model_pin,
    add_where_pin,
    add_why_pin,
    add_wildcard_pin,
    connected_addressed_sinks,
    connected_git_url,
    connected_model,
    current_graph,
    member_id_from_node,
)
from samdesk_contracts.chrome import BUTTON, GATE
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.signal import FieldInbox

WHEN_NOW = "now"
_LABEL_LIMIT = 16

BTN_W = layout.W_S
DEFAULT_WIDTH = BTN_W + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = 4 * layout.ROW_H + 3 * layout.ITEM_SPACING[1] + 2 * layout.NODE_PADDING[1]

_LIVE: dict[str, "WorkStage"] = {}


def _brief(text: str, fallback: str) -> str:
    raw = str(text or "").strip()
    if not raw:
        return fallback
    if len(raw) <= _LABEL_LIMIT:
        return raw
    return raw[: _LABEL_LIMIT - 1] + "…"


def assemble_package(
    fields: Mapping[str, Any],
    *,
    who: str,
    what: str,
    where: str,
    graphtype: str,
) -> dict[str, Any]:
    """The factory package: who, what, when, where, and why.

    ``model`` is copied from who so a factory launch reads the same string.
    An empty who does not invent a model.
    """
    payload = {key: value for key, value in dict(fields).items() if key != "model"}
    why = str(payload.get("why") or payload.get("instructions") or "")
    repo = (what or str(payload.get("repo_url") or "")).strip()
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
        self._idle_theme = self._pad_theme(BUTTON)
        self._hot_theme = self._pad_theme(GATE)

        pins = (
            (
                add_wildcard_pin(
                    tag_prefix,
                    role="in",
                    node="work_stage",
                    on_pulse=self.stamp,
                    caption="",
                ),
                "when_btn",
                WHEN_NOW,
                "when",
            ),
            (
                add_model_pin(tag_prefix, role="in", node="work_stage", caption=""),
                "who_btn",
                "who",
                "who",
            ),
            (
                add_git_pin(tag_prefix, role="in", node="work_stage", caption=""),
                "what_btn",
                "what",
                "what",
            ),
            (
                add_why_pin(tag_prefix, role="in", node="work_stage", caption=""),
                "why_btn",
                "why",
                "why",
            ),
        )
        where_pin = add_where_pin(tag_prefix, role="out", node="work_stage", caption="")
        for pin, _suffix, _label, tip in pins:
            for spacer in dpg.get_item_children(pin, 1) or ():
                dpg.configure_item(spacer, show=False)
            layout.tooltip(pin, tip)
        for spacer in dpg.get_item_children(where_pin, 1) or ():
            dpg.configure_item(spacer, show=False)
        layout.tooltip(where_pin, "where")

        with self._layout:
            for pin, suffix, label, tip in pins:
                layout.button(
                    pin,
                    self._tag(suffix),
                    label,
                    BTN_W,
                    tooltip=tip,
                    scope=self._layout,
                )
        if self._idle_theme is not None:
            dpg.bind_item_theme(self._tag("when_btn"), self._idle_theme)
        dpg.set_item_user_data(parent, self.attach())
        self._start()
        _LIVE[tag_prefix] = self

    def _pad_theme(self, face):
        with dpg.theme() as theme:
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, face)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, face)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, face)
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
            bind = getattr(bus, "bind_wildcard", None)
            if callable(bind):
                bind(f"{key}::wildcard.in", self.stamp)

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
        what = connected_git_url(self._root_tag) or ""
        self._label("who_btn", _brief(who, "who"), who or "who")
        self._label("what_btn", _brief(what, "what"), what or "what")

    def stamp(self) -> None:
        """WILDCARD arrival. When stays now."""
        self._flash = 1.0
        self._paint()

    def _label(self, suffix: str, label: str, tip: str) -> None:
        tag = self._tag(suffix)
        if dpg.does_item_exist(tag):
            dpg.configure_item(tag, label=label)
        tip_tag = f"{tag}::tip_text"
        if dpg.does_item_exist(tip_tag):
            dpg.set_value(tip_tag, tip)

    def _paint(self) -> None:
        tag = self._tag("when_btn")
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
        what = connected_git_url(self._root_tag) or ""
        first, *rest = sinks
        payload = assemble_package(
            fields,
            who=who,
            what=what,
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
    """STAMP. A wildcard arrived. When stays now."""
    node = _LIVE.get(tag_prefix)
    if node is not None:
        node.stamp()


def ensure_listen(tag_prefix: str, timeout: float = 3.0) -> bool:
    """Block until this stage is subscribed to its WHY channel."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.ensure_listen(timeout)
