"""Switch — one task in, two ways out.

Work stage hands the package (who, what, when, why) to a factory on TASK.
This node is that TASK input. UPPER and LOWER are TASK outputs. Tap
points the input at one of them; the other stays cabled and quiet. The arm
on the face is that choice.
"""

from __future__ import annotations

import threading
from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
import redis
from samdesk_contracts import (
    clear_fe_error,
    log_fe_error,
    redis_connect,
    resolve_redis_url,
)
from samdesk_ui import node_select
from samdesk_ui import layout
from samdesk_ui.cables import (
    add_task_pin,
    connected_addressed_inputs,
    current_graph,
    member_id_from_node,
)
from samdesk_contracts.chrome import BUTTON, GATE, INK, PAPER, STATUS_FAIL, costume_for
from samdesk_ui.hit_test import item_state, screen_rect
from samdesk_contracts.parameters import coerce_parameters
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.signal import FieldInbox

PARAM_ROUTE = "ROUTE"
PIN_UPPER = "upper"
PIN_LOWER = "lower"
PIN_IN = "task"

TAP = "tap"
TAP_TIP = "switch the live output"

# The listener reconnects until shutdown. The wait doubles up to the cap.
LISTEN_RETRY_SEC = 0.5
LISTEN_RETRY_MAX_SEC = 8.0
# Fallback before a font is loaded. build_ui measures the live face.
DEFAULT_WIDTH = layout.label_control_width(8 * 9) + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = 4 * layout.ROW_H + 3 * layout.ITEM_SPACING[1] + 2 * layout.NODE_PADDING[1]

_LIVE: dict[str, "Switch"] = {}
_CLEAR = (0, 0, 0, 0)
# Screen-space clip codes. Y grows downward, matching Dear PyGui rects.
_INSIDE, _LEFT, _RIGHT, _BOTTOM, _TOP = 0, 1, 2, 4, 8


def face_width() -> int:
    """Face width. The longest whole line, not the 160px token."""
    costume = costume_for("Switch")
    return layout.snug_face_width([TAP], title=costume.title, caption=costume.caption)


def _shift_point(
    point: tuple[float, float] | None, shift: tuple[float, float]
) -> tuple[float, float] | None:
    if point is None:
        return None
    return (point[0] + shift[0], point[1] + shift[1])


def _shift_rect(
    rect: tuple[float, float, float, float], shift: tuple[float, float]
) -> tuple[float, float, float, float]:
    dx, dy = shift
    return (rect[0] + dx, rect[1] + dy, rect[2] + dx, rect[3] + dy)


def arm_shift(
    previous: tuple[float, float] | None,
    current: tuple[float, float] | None,
) -> tuple[float, float]:
    """How far the arm must move to stay on the pins.

    Item rects lag the node editor by a frame while the canvas moves.
    ``current`` is the origin the editor will draw this frame. ``previous``
    is that origin last frame, which is the frame the item rects still
    describe. The difference is the lag.
    """
    if previous is None or current is None:
        return (0.0, 0.0)
    return (current[0] - previous[0], current[1] - previous[1])


def normalize_route(value: object) -> str:
    """``lower`` selects the lower output. Anything else is the upper one."""
    if str(value or "").strip().lower() == PIN_LOWER:
        return PIN_LOWER
    return PIN_UPPER


def live_inputs(inputs: list[dict[str, str]], *, member_id: str) -> list[dict[str, str]]:
    """Drop a cable that lands back on this switch."""
    kept: list[dict[str, str]] = []
    for input in inputs:
        input_id = str(input.get("input_id") or "").strip()
        if input_id and input_id != member_id:
            kept.append({"input_id": input_id, "graphtype": str(input.get("graphtype") or "")})
    return kept


def payloads_for(
    fields: Mapping[str, Any], inputs: list[dict[str, str]]
) -> list[tuple[str, dict[str, Any]]]:
    """One payload per live input. The first keeps the order id.

    ``where`` becomes the destination node, which is the computer. Further
    inputs get a fresh order id when they are dispatched.
    """
    routed: list[tuple[str, dict[str, Any]]] = []
    for index, input in enumerate(inputs):
        payload = {key: value for key, value in dict(fields).items() if key not in ("input_id", "sink_id")}
        place = str(input.get("graphtype") or "").strip()
        if place:
            payload["where"] = place
            payload["graphtype"] = place
        if index:
            payload.pop("order_id", None)
        routed.append((str(input["input_id"]), payload))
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
        self._fault_theme = None
        # What the listener thread last failed at. Empty is healthy. The UI
        # thread paints it on the tap button.
        self._fault = ""
        self._face_w = layout.W_XS
        self._origin: tuple[float, float] | None = None
        self._im_ids: dict[int, int] = {}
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
        self._face_w = face_width()
        self._idle_theme = self._button_theme(_CLEAR, PAPER, PAPER)
        self._hot_theme = self._button_theme(GATE, INK, GATE)
        self._fault_theme = self._button_theme(_CLEAR, STATUS_FAIL, STATUS_FAIL)

        with self._layout, dpg.node_attribute(
            parent=parent, attribute_type=dpg.mvNode_Attr_Static
        ) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            toggle = self._tag("toggle")
            layout.button(
                body,
                toggle,
                TAP,
                self._face_w,
                tooltip=TAP_TIP,
                callback=self._on_toggle,
            )
            layout.mark_label_width(toggle)
        dpg.bind_item_theme(self._tag("toggle"), self._idle_theme)

        pins = (
            (PIN_UPPER, "out", "upper output"),
            (PIN_IN, "in", "task in"),
            (PIN_LOWER, "out", "lower output"),
        )
        for name, role, tip in pins:
            pin = add_task_pin(
                tag_prefix, role=role, node="Switch", caption="", name=name
            )
            self._face(pin, name)
            layout.tooltip(pin, tip)

        dpg.set_item_user_data(parent, self.attach())
        self._built = True
        self._start()
        self._paint()
        _LIVE[tag_prefix] = self

    def _face(self, pin: str, name: str) -> None:
        """A row the arm can measure. The pin sits on the edge of this row."""
        for child in dpg.get_item_children(pin, 1) or ():
            dpg.configure_item(child, show=False)
        tag = self._tag(f"{name}_face")
        dpg.add_drawlist(parent=pin, tag=tag, width=self._face_w, height=layout.ROW_H)
        self._layout.record(tag, self._face_w, layout.ROW_H)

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
        if self._flash > 0.12:
            theme = self._hot_theme
        else:
            theme = self._fault_theme if self._fault else self._idle_theme
        if theme is not None:
            dpg.bind_item_theme(self._tag("toggle"), theme)
        self._paint_fault_tip()
        self._paint_arm()

    def _paint_fault_tip(self) -> None:
        """The reason rides on the tap tooltip while the switch is failing."""
        tip = f"{self._tag('toggle')}::tip"
        if not dpg.does_item_exist(tip):
            return
        children = dpg.get_item_children(tip, 1) or ()
        if not children:
            return
        text = self._fault or TAP_TIP
        if dpg.get_value(children[0]) != text:
            dpg.set_value(children[0], text)

    def _paint_arm(self) -> None:
        shift = self._take_shift()
        layer = self._tag("arm")
        arrow = self._tag("arm_line")
        if not dpg.does_item_exist(layer):
            dpg.add_viewport_drawlist(tag=layer, front=True)
        segment = self._arm_segment(shift)
        zoom = self._zoom()
        color = GATE if self._flash > 0.12 else PAPER
        thickness = max(1.0, 2.0 * zoom)
        size = max(6, int(round(11 * zoom)))
        if segment is None:
            if dpg.does_item_exist(arrow):
                dpg.configure_item(arrow, show=False)
            return
        tail, head = segment
        if dpg.does_item_exist(arrow):
            dpg.configure_item(
                arrow,
                p1=list(head),
                p2=list(tail),
                color=list(color),
                thickness=thickness,
                size=size,
                show=True,
            )
            return
        dpg.draw_arrow(
            list(head),
            list(tail),
            parent=layer,
            tag=arrow,
            color=color,
            thickness=thickness,
            size=size,
        )

    def _arm_segment(
        self, shift: tuple[float, float]
    ) -> tuple[tuple[float, float], tuple[float, float]] | None:
        start = _shift_point(self._pin_point(PIN_IN, "in"), shift)
        end = _shift_point(self._pin_point(self._route, "out"), shift)
        if start is None or end is None:
            return None
        clip = self._clip_rect(shift)
        if clip is None:
            return None
        return clip_segment(start, end, clip)

    def _take_shift(self) -> tuple[float, float]:
        origin = self._editor_origin()
        shift = arm_shift(self._origin, origin)
        self._origin = origin
        return shift

    def _editor_origin(self) -> tuple[float, float] | None:
        """Screen origin ImNodes will draw this frame, or None when it cannot be read.

        The item-state border lags a drag, so it is not a stand-in here.
        """
        editor = "graph_editor"
        if not dpg.does_item_exist(editor) or not dpg.does_item_exist(self._root_tag):
            return None
        try:
            node_select.refresh_node_ids(editor, self._im_ids)
            uuid = dpg.get_alias_id(self._root_tag)
        except Exception:
            return None
        if not uuid:
            return None
        im_id = self._im_ids.get(int(uuid))
        if im_id is None:
            return None
        rect = node_select.visual_screen_rect(int(im_id))
        if rect is None:
            return None
        return (float(rect[0]), float(rect[1]))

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

    def _clip_rect(
        self, shift: tuple[float, float] = (0.0, 0.0)
    ) -> tuple[float, float, float, float] | None:
        node = screen_rect(item_state(self._root_tag))
        if node is None:
            return None
        reach = 16.0 * self._zoom()
        wide = _shift_rect(
            (node[0] - reach, node[1], node[2] + reach, node[3]),
            shift,
        )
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

    def _drop_connection(self) -> None:
        """Close the pubsub and the client so the next pass starts clean."""
        inbox, self._inbox = self._inbox, None
        if inbox is not None:
            try:
                inbox.close()
            except Exception:  # noqa: BLE001
                pass
        client, self._redis = self._redis, None
        closer = getattr(client, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:  # noqa: BLE001
                pass

    def _listen(self) -> None:
        """Hold the WORK subscription until shutdown.

        A lost connection or a failed subscribe is retried with a growing wait
        (``LISTEN_RETRY_SEC`` up to ``LISTEN_RETRY_MAX_SEC``). Each failure is
        shown on the tap button and in the canvas log; the first good
        subscribe clears it. An order published while the switch is between
        connections is refused by the sender (``WorkUndelivered``).
        """
        wait = LISTEN_RETRY_SEC
        while not self._stop.is_set():
            try:
                self._connect()
                if self._redis is None:
                    raise ConnectionError(f"Redis unreachable at {self.redis_url}")
                if not self._member_id:
                    return
                inbox = FieldInbox(self._redis, work_wire.work_channel(self._member_id))
                inbox.listen()
                self._inbox = inbox
                self._listening.set()
                self._set_fault("")
                wait = LISTEN_RETRY_SEC
                self._pump(inbox)
            except Exception as exc:  # noqa: BLE001 - the loop must outlive Redis
                self._listening.clear()
                self._drop_connection()
                if self._stop.is_set():
                    return
                self._set_fault(f"listener down — {exc}", exc)
                if self._stop.wait(wait):
                    return
                wait = min(wait * 2, LISTEN_RETRY_MAX_SEC)

    def _pump(self, inbox: FieldInbox) -> None:
        """Forward each published reference. One bad message does not end the loop."""
        while not self._stop.is_set():
            try:
                batch = inbox.drain(timeout=0.2)
            except ValueError as exc:  # an undecodable payload, not a lost link
                self._set_fault(f"unreadable WORK signal — {exc}", exc)
                continue
            for fields in batch:
                key = str(fields.get("key") or "")
                if not key:
                    continue
                try:
                    self._forward(key)
                except Exception as exc:  # noqa: BLE001
                    self._set_fault(f"could not forward {key} — {exc}", exc)
                    if isinstance(
                        exc,
                        (
                            redis.exceptions.ConnectionError,
                            redis.exceptions.TimeoutError,
                            OSError,
                        ),
                    ):
                        raise

    def _set_fault(self, text: str, exc: BaseException | None = None) -> None:
        """Show (or clear, with empty text) what is wrong. Safe from any thread."""
        self._fault = text
        if text:
            log_fe_error("Switch", text, exc, instance=self._root_tag)
        else:
            clear_fe_error("Switch", instance=self._root_tag)

    def ensure_listen(self, timeout: float = 3.0) -> bool:
        return self._listening.wait(timeout)

    def _forward(self, key: str) -> None:
        if self._redis is None or not self._member_id:
            return
        try:
            fields = work_wire.load_work(self._redis, key)
        except ValueError:
            return
        if str(fields.get("input_id") or fields.get("sink_id") or "").strip() != self._member_id:
            return
        inputs = live_inputs(
            connected_addressed_inputs(self._root_tag, self._route),
            member_id=self._member_id,
        )
        if not inputs:
            # The order was consumed from the channel; say so instead of
            # dropping it quietly. The hash stays for inspection.
            self._set_fault(
                f"no input on the {self._route} output — "
                f"order {fields.get('order_id') or key} not forwarded"
            )
            return
        missed: list[work_wire.WorkUndelivered] = []
        for input_id, payload in payloads_for(fields, inputs):
            try:
                work_wire.dispatch_work(self._redis, input_id, payload)
            except work_wire.WorkUndelivered as exc:
                missed.append(exc)
        if missed:
            raise work_wire.WorkUndelivered(
                f"input not listening — {', '.join(m.input_id for m in missed)} "
                f"missed order {fields.get('order_id') or key}",
                order_id=missed[0].order_id,
                input_id=missed[0].input_id,
            )
        self._flash = 1.0
        self._set_fault("")

    def shutdown(self) -> None:
        self._stop.set()
        inbox = self._inbox
        self._inbox = None
        if inbox is not None:
            inbox.close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self._drop_connection()
        if self._built:
            layer = self._tag("arm")
            if dpg.does_item_exist(layer):
                dpg.delete_item(layer)
            for theme in (self._idle_theme, self._hot_theme, self._fault_theme):
                if theme is not None and dpg.does_item_exist(theme):
                    dpg.delete_item(theme)
        self._idle_theme = None
        self._hot_theme = None
        self._fault_theme = None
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
    """Block until this switch is subscribed to its WORK channel."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.ensure_listen(timeout)


def preview_fixtures(state: str) -> dict | None:
    """``empty`` throws to the upper output. ``one`` throws to the lower."""
    if state == "empty":
        return {"parameters": {PARAM_ROUTE: PIN_UPPER}}
    if state == "one":
        return {"parameters": {PARAM_ROUTE: PIN_LOWER}}
    return None
