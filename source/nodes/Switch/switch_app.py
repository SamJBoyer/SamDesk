"""Switch view — one task in, two ways out.

Logic lives in ``switch_model`` (the route and the forward). This module
draws the face and the routing arm, and forwards the tap as ``TOGGLE``.

Work stage hands the package (who, what, when, why) to a factory on TASK.
This node is that TASK input. UPPER and LOWER are TASK outputs. Tap
points the input at one of them; the other stays cabled and quiet. The arm
on the face is that choice (view only: it is drawn from ``state["route"]``).

The TASK input is served in the model (``address_sink``). In the canvas the
hosted model's WORK listener (``samdesk_ui.work_listener``) holds the
``WORK:<member_id>`` subscription and hands each order to ``on_address`` on
its thread. It stays unsubscribed while a graph runner hosts the member
(runner.md, the passive-copy rule).
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import (
    clear_fe_error,
    log_fe_error,
    redis_connect,  # noqa: F401 - older callers patch it here
    resolve_redis_url,
)
from samdesk_ui import node_select
from samdesk_ui import layout
from samdesk_ui.cables import (
    add_task_pin,
    connected_addressed_inputs,
    current_graph,
)
from samdesk_ui.hosted_model import ModelView
from samdesk_contracts.chrome import BUTTON, GATE, INK, PAPER, STATUS_FAIL, costume_for
from samdesk_ui.hit_test import item_state, screen_rect
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.signal import FieldInbox  # noqa: F401 - older callers patch it here

from switch_model import (  # noqa: F401 - re-exported for older callers
    PARAM_ROUTE,
    PIN_IN,
    PIN_LOWER,
    PIN_UPPER,
    SwitchModel,
    live_inputs,
    normalize_route,
    payloads_for,
)

TAP = "tap"
TAP_TIP = "switch the live output"

# The listener reconnects until shutdown. The wait doubles up to the cap.
LISTEN_RETRY_SEC = 0.5
LISTEN_RETRY_MAX_SEC = 8.0
FLASH_SEC = 0.16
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



def _payloads(fields: Mapping[str, Any], inputs: list[dict[str, str]]) -> list:
    # Looked up at call time, so a test that patches ``payloads_for`` here sees it.
    return payloads_for(fields, inputs)


def _forward_orders(
    redis: Any, tag_prefix: str, fields: Mapping[str, Any], *, pin: str, sender: str
) -> list[str]:
    """``forward_to_connected_inputs``, with the cable lookup and payloads routed through this module."""
    return work_wire.forward_to_inputs(
        redis,
        connected_addressed_inputs(tag_prefix, pin),
        fields,
        sender=sender,
        pin=pin,
        payloads=_payloads,
    )


class Switch(ModelView):
    model_class = SwitchModel

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        self._flash = 0.0
        self._built = False
        self._idle_theme = None
        self._hot_theme = None
        self._fault_theme = None
        # What the WORK listener last failed at. Empty is healthy.
        self._listen_fault = ""
        self._logged = ""
        self._seen: Optional[tuple[int, int]] = None
        self._face_w = layout.W_XS
        self._origin: tuple[float, float] | None = None
        self._im_ids: dict[int, int] = {}
        self.redis_url = resolve_redis_url()

    def _hosted_options(self) -> dict[str, Any]:
        return {
            "forwarder": _forward_orders,
            "observe": self.observe,
            "listen_report": self._set_fault,
        }

    @property
    def route(self) -> str:
        return str(self.state().get("route") or PIN_UPPER)

    # --- older names: the model's state and the listener's handles ----------

    @property
    def _route(self) -> str:
        return self.route

    @property
    def _member_id(self) -> str:
        return self.hosted.member_id

    @_member_id.setter
    def _member_id(self, value: str) -> None:
        self.hosted.member_id = value

    @property
    def _fault(self) -> str:
        return self._listen_fault or self.model.fault

    @property
    def _listener(self):
        return self.hosted.listener

    @property
    def _stop(self):
        return self._listener._stop

    @property
    def _listening(self):
        return self._listener._listening

    @property
    def _thread(self):
        return self._listener._thread

    @property
    def _inbox(self):
        return self._listener._inbox

    @property
    def _redis(self):
        return self._listener._redis

    @_redis.setter
    def _redis(self, value: Any) -> None:
        self._listener._redis = value

    def _pump(self, inbox: Any) -> None:
        self._listener._pump(inbox)

    def _forward(self, key: str) -> None:
        self._listener._forward(key)

    # --- build --------------------------------------------------------------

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

        self._built = True
        _LIVE[tag_prefix] = self
        dpg.set_item_user_data(parent, self.attach())
        self._paint()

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

    # --- the WORK listener ----------------------------------------------------

    def listen(self) -> None:
        self._start()

    def _start(self) -> None:
        listener = self._listener
        if listener is None:
            return
        listener.retry_sec = LISTEN_RETRY_SEC
        listener.retry_max_sec = LISTEN_RETRY_MAX_SEC
        self.hosted.listen()

    def ensure_listen(self, timeout: float = 3.0) -> bool:
        return self._listener.wait_ready(timeout)

    def _set_fault(self, text: str, exc: BaseException | None = None) -> None:
        """The listener's fault (or ``""``). Safe from any thread."""
        self._listen_fault = text
        if text:
            log_fe_error("Switch", text, exc, instance=self._root_tag)
        else:
            clear_fe_error("Switch", instance=self._root_tag)

    def observe(self, state: dict[str, Any]) -> None:
        """Send a new model fault to the canvas log (any thread, no Dear PyGui)."""
        fault = str(state.get("fault") or "")
        if fault == self._logged:
            return
        self._logged = fault
        if fault:
            log_fe_error("Switch", fault, instance=self._root_tag)
        else:
            clear_fe_error("Switch", instance=self._root_tag)

    # --- view -----------------------------------------------------------------

    def toggle(self) -> None:
        """TOGGLE on the hosted model: flip which output the input feeds."""
        self.request("TOGGLE")

    def _on_toggle(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.toggle()

    def render(self, state: dict[str, Any]) -> None:
        seen = (int(state.get("toggles") or 0), int(state.get("forwarded") or 0))
        if self._seen is not None and seen != self._seen:
            self._flash = 1.0
        self._seen = seen
        self._paint()

    def frame(self, dt: float) -> None:
        self._flash = max(0.0, self._flash - dt / FLASH_SEC)
        self._paint()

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
        text = self._fault or str(self.state().get("passive") or "") or TAP_TIP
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
        end = _shift_point(self._pin_point(self.route, "out"), shift)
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


    def shutdown(self) -> None:
        # The listener leaves before its pub/sub closes (``HostedModel.close``).
        super().shutdown()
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
