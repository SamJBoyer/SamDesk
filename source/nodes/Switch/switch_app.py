"""Switch — one work order in, two ways out.

Work stage hands the package (who, what, when, why) to a factory on WHERE.
This node is that WHERE sink. UPPER and LOWER are WHERE sources. TOGGLE
points the input at one of them; the other stays cabled and quiet. The arm
on the face is that choice.
"""

from __future__ import annotations

import threading
from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import layout, redis_connect, resolve_redis_url
from samdesk_contracts.cables import (
    add_where_pin,
    connected_addressed_sinks,
    current_graph,
    member_id_from_node,
)
from samdesk_contracts.chrome import BUTTON, GATE, INK, PAPER, costume_for
from samdesk_contracts.hit_test import item_state, screen_rect
from samdesk_contracts.parameters import coerce_parameters
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.signal import FieldInbox

PARAM_ROUTE = "ROUTE"
PIN_UPPER = "upper"
PIN_LOWER = "lower"
PIN_IN = "where"

TAP = "tap"
# Catalog fallback. The live button measures its text in ``face_width``.
DEFAULT_WIDTH = layout.W_XS + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = 4 * layout.ROW_H + 3 * layout.ITEM_SPACING[1] + 2 * layout.NODE_PADDING[1]

_LIVE: dict[str, "Switch"] = {}
_CLEAR = (0, 0, 0, 0)
# Screen-space clip codes. Y grows downward, matching Dear PyGui rects.
_INSIDE, _LEFT, _RIGHT, _BOTTOM, _TOP = 0, 1, 2, 4, 8


def face_width() -> int:
    """Button width. The card is only as wide as its widest text, and the button fills it."""
    costume = costume_for("switch")
    return layout.control_width(
        TAP,
        floor=max(layout.text_px(costume.title), layout.text_px(costume.caption)),
    )


def normalize_route(value: object) -> str:
    """``lower`` selects the lower output. Anything else is the upper one."""
    if str(value or "").strip().lower() == PIN_LOWER:
        return PIN_LOWER
    return PIN_UPPER


def live_sinks(sinks: list[dict[str, str]], *, member_id: str) -> list[dict[str, str]]:
    """Drop a cable that lands back on this switch."""
    kept: list[dict[str, str]] = []
    for sink in sinks:
        sink_id = str(sink.get("sink_id") or "").strip()
        if sink_id and sink_id != member_id:
            kept.append({"sink_id": sink_id, "graphtype": str(sink.get("graphtype") or "")})
    return kept


def payloads_for(
    fields: Mapping[str, Any], sinks: list[dict[str, str]]
) -> list[tuple[str, dict[str, Any]]]:
    """One payload per live sink. The first keeps the order id.

    ``where`` becomes the destination node, which is the computer. Further
    sinks get a fresh order id when they are dispatched.
    """
    routed: list[tuple[str, dict[str, Any]]] = []
    for index, sink in enumerate(sinks):
        payload = {key: value for key, value in dict(fields).items() if key != "sink_id"}
        place = str(sink.get("graphtype") or "").strip()
        if place:
            payload["where"] = place
            payload["graphtype"] = place
        if index:
            payload.pop("order_id", None)
        routed.append((str(sink["sink_id"]), payload))
    return routed


def clip_segment(
    start: tuple[float, float],
    end: tuple[float, float],
    rect: tuple[float, float, float, float],
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """Cohen–Sutherland clip of ``start`` → ``end`` to ``(left, top, right, bottom)``."""
    left, top, right, bottom = rect

    def code(x: float, y: float) -> int:
        bits = _INSIDE
        if x < left:
            bits |= _LEFT
        elif x > right:
            bits |= _RIGHT
        if y < top:
            bits |= _TOP
        elif y > bottom:
            bits |= _BOTTOM
        return bits

    x0, y0 = start
    x1, y1 = end
    c0, c1 = code(x0, y0), code(x1, y1)
    for _ in range(8):
        if c0 == 0 and c1 == 0:
            return (x0, y0), (x1, y1)
        if c0 & c1:
            return None
        pick = c0 or c1
        if pick & _TOP:
            if y1 == y0:
                return None
            x = x0 + (x1 - x0) * (top - y0) / (y1 - y0)
            y = top
        elif pick & _BOTTOM:
            if y1 == y0:
                return None
            x = x0 + (x1 - x0) * (bottom - y0) / (y1 - y0)
            y = bottom
        elif pick & _RIGHT:
            if x1 == x0:
                return None
            y = y0 + (y1 - y0) * (right - x0) / (x1 - x0)
            x = right
        else:
            if x1 == x0:
                return None
            y = y0 + (y1 - y0) * (left - x0) / (x1 - x0)
            x = left
        if pick == c0:
            x0, y0 = x, y
            c0 = code(x0, y0)
        else:
            x1, y1 = x, y
            c1 = code(x1, y1)
    return None


def intersect_rects(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> tuple[float, float, float, float] | None:
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[2], b[2]), min(a[3], b[3])
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


class Switch:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        values = coerce_parameters(parameters)
        self._route = normalize_route(values.get(PARAM_ROUTE, PIN_UPPER))
        self._root_tag = "primary"
        self._member_id = ""
        self._layout = layout.LayoutScope()
        self._redis = None
        self._inbox: Optional[FieldInbox] = None
        self._stop = threading.Event()
        self._listening = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._flash = 0.0
        self._built = False
        self._idle_theme = None
        self._hot_theme = None
        self.redis_url = resolve_redis_url()

    @property
    def route(self) -> str:
        return self._route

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
        _ = width, height
        self._idle_theme = self._button_theme(_CLEAR, PAPER, PAPER)
        self._hot_theme = self._button_theme(GATE, INK, GATE)

        row_w = face_width()
        with self._layout, dpg.node_attribute(
            parent=parent, attribute_type=dpg.mvNode_Attr_Static
        ) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            layout.button(
                body,
                self._tag("toggle"),
                TAP,
                row_w,
                tooltip="switch the live output",
                callback=self._on_toggle,
            )
        dpg.bind_item_theme(self._tag("toggle"), self._idle_theme)

        pins = (
            (PIN_UPPER, "out", "upper output"),
            (PIN_IN, "in", "work order in"),
            (PIN_LOWER, "out", "lower output"),
        )
        for name, role, tip in pins:
            pin = add_where_pin(
                tag_prefix, role=role, node="switch", caption="", name=name
            )
            self._face(pin, name, row_w)
            layout.tooltip(pin, tip)

        dpg.set_item_user_data(parent, self.attach())
        self._built = True
        self._start()
        self._paint()
        _LIVE[tag_prefix] = self

    def _face(self, pin: str, name: str, width: int) -> None:
        """A row the arm can measure. The pin sits on the edge of this row."""
        for child in dpg.get_item_children(pin, 1) or ():
            dpg.configure_item(child, show=False)
        tag = self._tag(f"{name}_face")
        dpg.add_drawlist(parent=pin, tag=tag, width=width, height=layout.ROW_H)
        self._layout.record(tag, width, layout.ROW_H)

    def _button_theme(self, fill, text, border):
        with dpg.theme() as theme:
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, fill)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, BUTTON)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, GATE)
                dpg.add_theme_color(dpg.mvThemeCol_Text, text)
                dpg.add_theme_color(dpg.mvThemeCol_Border, border)
                dpg.add_theme_style(dpg.mvStyleVar_FrameBorderSize, 1)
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

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def evaluate(self, dt: float) -> None:
        self._flash = max(0.0, self._flash - dt / 0.16)
        self._paint()

    def toggle(self) -> None:
        """Flip which output the input feeds."""
        self._route = PIN_LOWER if self._route == PIN_UPPER else PIN_UPPER
        self._flash = 1.0
        self._paint()

    def _on_toggle(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.toggle()

    def _ui(self) -> bool:
        # Dear PyGui segfaults if asked about items before a context exists.
        return self._built

    def _paint(self) -> None:
        if not self._ui():
            return
        theme = self._hot_theme if self._flash > 0.12 else self._idle_theme
        if theme is not None:
            dpg.bind_item_theme(self._tag("toggle"), theme)
        self._paint_arm()

    def _paint_arm(self) -> None:
        layer = self._tag("arm")
        if not dpg.does_item_exist(layer):
            dpg.add_viewport_drawlist(tag=layer, front=True)
        dpg.delete_item(layer, children_only=True)
        start = self._pin_point(PIN_IN, "in")
        end = self._pin_point(self._route, "out")
        if start is None or end is None:
            return
        clip = self._clip_rect()
        if clip is None:
            return
        segment = clip_segment(start, end, clip)
        if segment is None:
            return
        tail, head = segment
        zoom = 1.0
        bus = current_graph()
        if bus is not None:
            zoom = float(getattr(bus, "zoom", 1.0) or 1.0)
        color = GATE if self._flash > 0.12 else PAPER
        dpg.draw_arrow(
            head,
            tail,
            parent=layer,
            color=color,
            thickness=max(1.0, 2.0 * zoom),
            size=max(6, int(round(11 * zoom))),
        )

    def _pin_point(self, name: str, role: str) -> tuple[float, float] | None:
        node = screen_rect(item_state(self._root_tag))
        row = screen_rect(item_state(self._tag(f"{name}_face")))
        if node is None or row is None:
            return None
        y = (row[1] + row[3]) / 2.0
        # The pin circle sits just outside the border. Land the head on it.
        reach = 12.0 * self._zoom()
        if role == "in":
            return node[0] - reach, y
        return node[2] + reach, y

    def _zoom(self) -> float:
        bus = current_graph()
        if bus is None:
            return 1.0
        return float(getattr(bus, "zoom", 1.0) or 1.0)

    def _clip_rect(self) -> tuple[float, float, float, float] | None:
        node = screen_rect(item_state(self._root_tag))
        if node is None:
            return None
        reach = 16.0 * self._zoom()
        wide = (node[0] - reach, node[1], node[2] + reach, node[3])
        board = None
        for tag in ("graph_editor_host", "graph_editor"):
            found = screen_rect(item_state(tag))
            if found is not None:
                board = found
                break
        if board is None:
            return wide
        return intersect_rects(wide, board)

    def _start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._listen, name="switch", daemon=True)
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
        if self._redis is None or not self._member_id:
            return
        try:
            fields = work_wire.load_work(self._redis, key)
        except ValueError:
            return
        if str(fields.get("sink_id") or "") != self._member_id:
            return
        sinks = live_sinks(
            connected_addressed_sinks(self._root_tag, self._route),
            member_id=self._member_id,
        )
        sent = False
        for sink_id, payload in payloads_for(fields, sinks):
            work_wire.dispatch_work(self._redis, sink_id, payload)
            sent = True
        if sent:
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
        self._redis = None
        if self._built:
            layer = self._tag("arm")
            if dpg.does_item_exist(layer):
                dpg.delete_item(layer)
            for theme in (self._idle_theme, self._hot_theme):
                if theme is not None and dpg.does_item_exist(theme):
                    dpg.delete_item(theme)
        self._idle_theme = None
        self._hot_theme = None
        self._built = False
        _LIVE.pop(self._root_tag, None)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    Switch(parameters).build_ui(
        parent, tag_prefix=tag_prefix, width=width, height=height
    )


def toggle(tag_prefix: str) -> None:
    """TOGGLE. Flip which output the hosted switch feeds."""
    node = _LIVE.get(tag_prefix)
    if node is not None:
        node.toggle()


def read_parameters(tag_prefix: str) -> dict[str, str]:
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    return {PARAM_ROUTE: node.route}


def ensure_listen(tag_prefix: str, timeout: float = 3.0) -> bool:
    """Block until this switch is subscribed to its WHERE channel."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.ensure_listen(timeout)


def preview_fixtures(state: str) -> dict | None:
    """``empty`` throws to the upper output. ``one`` throws to the lower."""
    if state == "empty":
        return {"parameters": {PARAM_ROUTE: PIN_UPPER}}
    if state == "one":
        return {"parameters": {PARAM_ROUTE: PIN_LOWER}}
    return None
