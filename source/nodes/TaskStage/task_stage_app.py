"""Task stage view — a work order and a model leave as a task for a factory.

Logic lives in ``task_stage_model`` (hold, release, the armed window, the
forward). This module draws the model's state and forwards input.

The rows read when, model, and the held order. Each row keeps the card's
measure and a hover tooltip, with no button face, no hover highlight, and no
click. Who arrives on MODEL. The work order arrives on WORK_ORDER. Issue
Selector, Merge Resolver, and Work Stage publish it. The stage has no repo
input. TASK names the factory.

The WORK_ORDER input is served in the model (``address_sink``). In the canvas
the hosted model's WORK listener (``samdesk_ui.work_listener``) holds the
``WORK:<member_id>`` subscription and hands each order to ``on_address`` on
its thread. It stays unsubscribed while a graph runner hosts the member
(runner.md, the passive-copy rule).

Older tests reach into the stage (``node._held``, ``node._lock``,
``node._pump``, ``node._redis``); those names are properties that read or poke
the model and the listener, never copies of their state.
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
from samdesk_ui import layout
from samdesk_ui.cables import (
    add_model_pin,
    add_task_pin,
    add_when_pin,
    add_work_order_pin,
    connected_addressed_inputs,
    connected_model,
)
from samdesk_ui.hosted_model import ModelView
from samdesk_ui.work_listener import is_closed_io as _is_closed_io  # noqa: F401
from samdesk_ui.work_listener import is_connection_error as _is_connection_error  # noqa: F401
from samdesk_contracts.chrome import GATE, PAPER, STATUS_FAIL, costume_for
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.signal import FieldInbox  # noqa: F401 - older callers patch it here

from task_stage_model import (  # noqa: F401 - re-exported for older callers
    ARM_SEC,
    EMPTY_NOTE,
    WHEN_NOW,
    TaskStageModel,
    assemble_package,
)

# Face words. The package fields stay who / what / when / where / why.
WHEN_WORD = "when"
WAITING_WORD = "waiting"
NOTHING_WORD = "nothing"
MODEL_WORD = "model"
ORDER_WORD = "order"
HELD_WORD = "held"
WHEN_TIP = "a pulse releases the held order"
WAITING_TIP = "waiting for WHEN"
MODEL_TIP = "model on the cable"
ORDER_TIP = "work order title or ref"
FACE_ROWS = (
    ("when", WHEN_WORD, WHEN_TIP),
    ("model", MODEL_WORD, MODEL_TIP),
    ("order", ORDER_WORD, ORDER_TIP),
)

# The listener reconnects until shutdown. The wait doubles up to the cap.
LISTEN_RETRY_SEC = 0.5
LISTEN_RETRY_MAX_SEC = 8.0

FLASH_SEC = 0.16

# Fallback before a font is loaded. build_ui measures the live face.
DEFAULT_WIDTH = layout.label_control_width(11 * 9) + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = 3 * layout.ROW_H + 2 * layout.ITEM_SPACING[1] + 2 * layout.NODE_PADDING[1]

_LIVE: dict[str, "TaskStage"] = {}
_CLEAR = (0, 0, 0, 0)


def face_width() -> int:
    """Row width. The face words, including the state words, and the title."""
    costume = costume_for("TaskStage")
    labels = [label for _suffix, label, _tip in FACE_ROWS]
    labels.extend((WAITING_WORD, NOTHING_WORD, HELD_WORD))
    return layout.snug_face_width(
        labels,
        title=costume.title,
        caption=costume.caption,
    )


def held_caption(fields: Mapping[str, Any] | None, *, width: int) -> str:
    """The face word for a held order: its title, else its ref, else ``held``.

    A string that does not fit the row stays in the tooltip. The row never
    clips it.
    """
    if not fields:
        return ORDER_WORD
    title = str(fields.get("title") or "").strip()
    ref = str(fields.get("ref") or "").strip()
    limit = max(1, int(width))
    for candidate in (title, ref):
        if candidate and layout.measure_label_width(candidate) <= limit:
            return candidate
    if title or ref:
        return HELD_WORD
    return ORDER_WORD


def held_detail(fields: Mapping[str, Any] | None) -> str:
    """Tooltip text: the whole title and ref, which the row may not fit."""
    if not fields:
        return ORDER_TIP
    title = str(fields.get("title") or "").strip()
    ref = str(fields.get("ref") or "").strip()
    parts = [part for part in (title, ref) if part]
    return " · ".join(parts) if parts else ORDER_TIP


def _read_input(tag_prefix: str, pin: str) -> Any:
    """The model's value inputs, read through this module (tests patch ``connected_model``)."""
    if pin == "model":
        return connected_model(tag_prefix) or None
    return None


def _forward_orders(
    redis: Any, tag_prefix: str, fields: Mapping[str, Any], *, pin: str, sender: str
) -> list[str]:
    """``forward_to_connected_inputs``, with the cable lookup routed through this module."""
    return work_wire.forward_to_inputs(
        redis, connected_addressed_inputs(tag_prefix, pin), fields, sender=sender, pin=pin
    )


class TaskStage(ModelView):
    model_class = TaskStageModel

    def __init__(self) -> None:
        super().__init__()
        self._flash = 0.0
        self._idle_theme = None
        self._hot_theme = None
        self._fault_theme = None
        self._face_w = 0
        # What the WORK listener last failed at. Empty is healthy.
        self._listen_fault = ""
        # The model fault last sent to the canvas log.
        self._logged = ""
        self._seen: Optional[tuple[int, int]] = None
        self.redis_url = resolve_redis_url()

    def _hosted_options(self) -> dict[str, Any]:
        import sys

        return {
            "forwarder": _forward_orders,
            "reader": _read_input,
            "observe": self.observe,
            "listen_report": self._set_fault,
            "io": sys.modules[__name__],
        }

    # --- older names: the model's state and the listener's handles ----------

    @property
    def _lock(self):
        return self.hosted._lock

    @property
    def _member_id(self) -> str:
        return self.hosted.member_id

    @_member_id.setter
    def _member_id(self, value: str) -> None:
        self.hosted.member_id = value

    def _poke(self, name: str, value: Any) -> None:
        def apply(model: TaskStageModel) -> None:
            setattr(model, name, value)
            model.changed()

        self.hosted.poke(apply)

    @property
    def _held(self) -> Optional[dict[str, Any]]:
        return self.model.held

    @_held.setter
    def _held(self, value: Optional[Mapping[str, Any]]) -> None:
        self._poke("held", None if value is None else dict(value))

    @property
    def _note(self) -> str:
        return self.model.note

    @_note.setter
    def _note(self, value: str) -> None:
        self._poke("note", str(value or ""))

    @property
    def _armed_until(self) -> float:
        return self.model.armed_until

    @_armed_until.setter
    def _armed_until(self, value: float) -> None:
        self._poke("armed_until", float(value))

    @property
    def _when_cabled(self) -> Optional[bool]:
        return self.model.when_cabled

    @_when_cabled.setter
    def _when_cabled(self, value: Optional[bool]) -> None:
        self._poke("when_cabled", value)

    @property
    def _fault(self) -> str:
        return self._listen_fault or self.model.fault

    @_fault.setter
    def _fault(self, value: str) -> None:
        self._poke("fault", str(value or ""))

    def _arm_open(self) -> bool:
        return self.model.arm_open()

    def _now(self) -> float:
        return self.model._now()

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
        self._idle_theme = self._flat_theme(PAPER)
        self._hot_theme = self._flat_theme(GATE)
        self._fault_theme = self._flat_theme(STATUS_FAIL)

        pins = (
            add_when_pin(tag_prefix, role="in", node="TaskStage", caption=""),
            add_model_pin(tag_prefix, role="in", node="TaskStage", caption=""),
            add_work_order_pin(tag_prefix, role="in", node="TaskStage", caption=""),
        )
        task_pin = add_task_pin(tag_prefix, role="out", node="TaskStage", caption="")
        for pin in (*pins, task_pin):
            for spacer in dpg.get_item_children(pin, 1) or ():
                dpg.configure_item(spacer, show=False)
        layout.tooltip(task_pin, "task")

        self._face_w = face_width()
        with self._layout:
            for pin, (suffix, label, tip) in zip(pins, FACE_ROWS, strict=True):
                tag = self._tag(suffix)
                layout.button(pin, tag, label, self._face_w, scope=self._layout)
                layout.mark_label_width(tag)
                with dpg.tooltip(parent=tag, tag=f"{tag}::tip"):
                    dpg.add_text(tip, wrap=layout.W_XL, tag=f"{tag}::tip_text")
                dpg.bind_item_theme(tag, self._idle_theme)
        _LIVE[tag_prefix] = self
        dpg.set_item_user_data(parent, self.attach())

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
            log_fe_error("TaskStage", text, exc, instance=self._root_tag)
        else:
            clear_fe_error("TaskStage", instance=self._root_tag)

    def observe(self, state: dict[str, Any]) -> None:
        """Send a new model fault to the canvas log (any thread, no Dear PyGui)."""
        fault = str(state.get("fault") or "")
        if fault == self._logged:
            return
        self._logged = fault
        if fault:
            log_fe_error("TaskStage", fault, instance=self._root_tag)
        else:
            clear_fe_error("TaskStage", instance=self._root_tag)

    # --- view -----------------------------------------------------------------

    def stamp(self) -> None:
        """STAMP on the hosted model: release the held order, or arm and say so."""
        self.request("STAMP")

    def render(self, state: dict[str, Any]) -> None:
        seen = (int(state.get("stamps") or 0), int(state.get("sent") or 0))
        if self._seen is not None and seen != self._seen:
            self._flash = 1.0
        self._seen = seen
        self._refresh_face(state)

    def frame(self, dt: float) -> None:
        self._flash = max(0.0, self._flash - dt / FLASH_SEC)
        self._refresh_face(self.state())

    def _label_limit(self) -> int:
        """Pixels the order row can show without clipping, at the current zoom."""
        tag = self._tag("order")
        try:
            size = (dpg.get_item_state(tag) or {}).get("rect_size")
        except Exception:  # noqa: BLE001
            size = None
        if size and float(size[0]) > 1.0:
            return int(size[0])
        return self._face_w or face_width()

    def _refresh_face(self, state: dict[str, Any]) -> None:
        if not self._widgets_live():
            return
        held = state.get("held")
        note = str(state.get("note") or "")
        waiting = bool(state.get("waiting"))
        if note and held is None:
            when_label, when_tip = NOTHING_WORD, EMPTY_NOTE
        elif waiting:
            when_label, when_tip = WAITING_WORD, WAITING_TIP
        else:
            when_label, when_tip = WHEN_WORD, WHEN_TIP
        self._set_label("when", when_label)
        self._set_tip("when", when_tip)
        self._set_tip("model", str(state.get("model") or "") or MODEL_TIP)
        if held is not None:
            self._set_label("order", held_caption(held, width=self._label_limit()))
            detail = held_detail(held)
            if waiting:
                detail = f"{detail} · {WAITING_TIP}"
        else:
            self._set_label("order", ORDER_WORD)
            detail = ORDER_TIP
        passive = str(state.get("passive") or "")
        if passive:
            detail = f"{detail} · {passive}"
        self._set_tip("order", detail)
        self._paint()
        self._paint_fault(self._listen_fault or str(state.get("fault") or ""))

    def _widgets_live(self) -> bool:
        # No build yet: do not touch Dear PyGui. A call with no context segfaults.
        if self._idle_theme is None:
            return False
        try:
            return bool(dpg.does_item_exist(self._tag("when")))
        except Exception:  # noqa: BLE001 — the viewport is already gone
            return False

    def _paint_fault(self, fault: str) -> None:
        """Red order row and the reason on its tooltip while the stage is failing."""
        tag = self._tag("order")
        if not dpg.does_item_exist(tag):
            return
        theme = self._fault_theme if fault else self._idle_theme
        if theme is not None:
            dpg.bind_item_theme(tag, theme)
        if fault:
            self._set_tip("order", fault)

    def _set_label(self, suffix: str, text: str) -> None:
        tag = self._tag(suffix)
        if not dpg.does_item_exist(tag):
            return
        current = str(dpg.get_item_configuration(tag).get("label") or "")
        if current != text:
            dpg.configure_item(tag, label=text)

    def _set_tip(self, suffix: str, text: str) -> None:
        tip_tag = f"{self._tag(suffix)}::tip_text"
        if dpg.does_item_exist(tip_tag) and dpg.get_value(tip_tag) != text:
            dpg.set_value(tip_tag, text)

    def _paint(self) -> None:
        tag = self._tag("when")
        theme = self._hot_theme if self._flash > 0.12 else self._idle_theme
        if theme is not None and dpg.does_item_exist(tag):
            dpg.bind_item_theme(tag, theme)

    def shutdown(self) -> None:
        # The listener leaves before its pub/sub closes (``HostedModel.close``).
        super().shutdown()
        for theme in (self._idle_theme, self._hot_theme, self._fault_theme):
            if theme is not None and dpg.does_item_exist(theme):
                dpg.delete_item(theme)
        self._idle_theme = None
        self._hot_theme = None
        self._fault_theme = None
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
    TaskStage().build_ui(parent, tag_prefix=tag_prefix, width=width, height=height)


def stamp(tag_prefix: str) -> None:
    """STAMP. A WHEN cable arrived. Release the held order, or arm and say so."""
    node = _LIVE.get(tag_prefix)
    if node is not None:
        node.stamp()


def ensure_listen(tag_prefix: str, timeout: float = 3.0) -> bool:
    """Block until this stage is subscribed to its WORK channel."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.ensure_listen(timeout)


def preview_fixtures(state: str) -> dict | None:
    """Held-order faces for layout preview. ``empty`` is the idle stage."""

    def feed(tag: str, fields: dict[str, str]) -> None:
        node = _LIVE[tag]
        node._when_cabled = True
        with node._lock:
            node._held = dict(fields)
            node._note = ""

    if state == "one":
        return {"feed": lambda tag: feed(tag, {"title": "Fix the lamp", "ref": "dev"})}
    if state == "long":
        return {
            "feed": lambda tag: feed(
                tag,
                {
                    "title": "Crash when the list is empty and the header wraps past the row",
                    "ref": "feature/a-very-long-branch-name",
                },
            )
        }
    return None
