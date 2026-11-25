"""Task stage — a work order and a model leave as a task for a factory.

The rows read when, model, and the held order. Each row keeps the card's
measure and a hover tooltip, with no button face, no hover highlight, and no
click. Who arrives on MODEL. The work order arrives on WORK_ORDER. Issue
Selector, Merge Resolver, and Work Stage publish it. The stage has no repo
input. TASK names the factory.

WHEN is the release. With no cable on WHEN, an order is sent on arrival, the
way saved graphs already work. With a cable, the stage holds the newest
unsent order and sends it when WHEN fires. A WHEN that finds nothing held
arms a short window and says so; the next order inside that window is the one
TASK. One WHEN releases one order. The package field ``when`` stays ``now``.

The listener thread owns the Redis connection. A WHEN on the frame thread
only records the release. The listener sends it, so that send cannot run
while the subscription read is in progress.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
import redis
from samdesk_contracts import (
    clear_fe_error,
    log_fe_error,
    redis_connect,
    resolve_redis_url,
)
from samdesk_ui import layout
from samdesk_ui.cables import (
    add_model_pin,
    add_task_pin,
    add_work_order_pin,
    add_when_pin,
    cable_field,
    connected_addressed_inputs,
    connected_model,
    current_graph,
    member_id_from_node,
    pin_tag,
)
from samdesk_contracts.chrome import GATE, PAPER, STATUS_FAIL, costume_for
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.signal import FieldInbox

WHEN_NOW = "now"

# One WHEN, one TASK. A pulse that beats the order stays armed this long.
ARM_SEC = 2.0

# Face words. The package fields stay who / what / when / where / why.
WHEN_WORD = "when"
WAITING_WORD = "waiting"
NOTHING_WORD = "nothing"
MODEL_WORD = "model"
ORDER_WORD = "order"
HELD_WORD = "held"
WHEN_TIP = "a pulse releases the held order"
WAITING_TIP = "waiting for WHEN"
EMPTY_NOTE = "nothing held"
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

# Fallback before a font is loaded. build_ui measures the live face.
DEFAULT_WIDTH = layout.label_control_width(11 * 9) + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = 3 * layout.ROW_H + 2 * layout.ITEM_SPACING[1] + 2 * layout.NODE_PADDING[1]

_LIVE: dict[str, "TaskStage"] = {}
_CLEAR = (0, 0, 0, 0)


def _is_connection_error(exc: BaseException) -> bool:
    """A lost Redis link, as opposed to a bad order."""
    return isinstance(
        exc,
        (redis.exceptions.ConnectionError, redis.exceptions.TimeoutError, OSError),
    )


def _is_closed_io(exc: BaseException) -> bool:
    """A pubsub read that failed because its socket was already closed."""
    if isinstance(exc, OSError) and exc.errno == 9:  # EBADF
        return True
    text = str(exc).lower()
    return "closed file" in text or "bad file descriptor" in text


def _close_quietly(client: Any) -> None:
    closer = getattr(client, "close", None)
    if callable(closer):
        try:
            closer()
        except Exception:  # noqa: BLE001
            pass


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


def assemble_package(
    fields: Mapping[str, Any],
    *,
    who: str,
    where: str,
    graphtype: str,
) -> dict[str, Any]:
    """The factory package: who, what, when, where, and why.

    The work order arrives on the work_order cable. The repo is the
    hash's ``what`` or ``repo_url``. ``model`` is copied from who so a
    factory launch reads the same string. An empty who does not invent a
    model.
    """
    payload = {key: value for key, value in dict(fields).items() if key != "model"}
    why = str(payload.get("why") or payload.get("instructions") or "")
    issue = str(payload.get("issue") or "").strip().lstrip("#")
    if issue:
        prefix = f"Act on #{issue}."
        if not why.startswith(prefix):
            why = f"{prefix}\n\n{why}" if why else prefix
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


class TaskStage:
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
        self._fault_theme = None
        # What the listener thread last failed at. Empty is healthy. The UI
        # thread paints it on the order row.
        self._fault = ""
        self._lock = threading.Lock()
        # Newest unsent order, while WHEN is cabled. None when the stage is
        # clear. A newer arrival replaces one that has not been sent.
        self._held: dict[str, Any] | None = None
        # Monotonic deadline. A WHEN with nothing held stays armed until then
        # and releases the next order that arrives inside the window.
        self._armed_until = 0.0
        # Shown on the when row after a WHEN found nothing to send.
        self._note = ""
        # Orders a WHEN released on the frame thread. The listener sends them.
        # The frame thread must not touch Redis: the listener is blocked in
        # the subscription read on this same client.
        self._pending: list[dict[str, Any]] = []
        # None reads the live WHEN cable. Tests set True or False.
        self._when_cabled: bool | None = None
        self._face_w = 0
        self.redis_url = resolve_redis_url()

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def _now(self) -> float:
        return time.monotonic()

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
        self._fault_theme = self._flat_theme(STATUS_FAIL)

        pins = (
            add_when_pin(
                tag_prefix,
                role="in",
                node="TaskStage",
                on_pulse=self.stamp,
                caption="",
            ),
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
        self._refresh_face()
        who = cable_field(connected_model(self._root_tag), "model")
        self._set_tip("model", who or MODEL_TIP)

    def _holds_for_when(self) -> bool:
        """True when a WHEN cable is seated, so orders wait for the pulse.

        ``_when_cabled`` overrides the live cable. Tests set it. Production
        leaves it ``None`` and reads the pin.
        """
        if self._when_cabled is not None:
            return self._when_cabled
        bus = current_graph()
        if bus is None:
            return False
        try:
            return bool(bus.connected(pin_tag(self._root_tag, "when", "in")))
        except Exception:  # noqa: BLE001 — a missing bus must not drop the order
            return False

    def _arm_open(self) -> bool:
        return self._armed_until > self._now()

    def _clear_hold(self) -> None:
        """Caller holds ``_lock``."""
        self._held = None
        self._armed_until = 0.0
        self._note = ""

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

    def _refresh_face(self) -> None:
        with self._lock:
            held = dict(self._held) if self._held else None
            note = self._note
            waiting = held is not None and self._holds_for_when()
        if not self._widgets_live():
            return
        if note and held is None:
            when_label, when_tip = NOTHING_WORD, EMPTY_NOTE
        elif waiting:
            when_label, when_tip = WAITING_WORD, WAITING_TIP
        else:
            when_label, when_tip = WHEN_WORD, WHEN_TIP
        self._set_label("when", when_label)
        self._set_tip("when", when_tip)
        if held is not None:
            self._set_label("order", held_caption(held, width=self._label_limit()))
            detail = held_detail(held)
            if waiting:
                detail = f"{detail} · {WAITING_TIP}"
        else:
            self._set_label("order", ORDER_WORD)
            detail = ORDER_TIP
        self._set_tip("order", detail)
        self._paint()
        self._paint_fault()

    def _widgets_live(self) -> bool:
        # No build yet: do not touch Dear PyGui. A call with no context segfaults.
        if self._idle_theme is None:
            return False
        try:
            return bool(dpg.does_item_exist(self._tag("when")))
        except Exception:  # noqa: BLE001 — the viewport is already gone
            return False

    def _paint_fault(self) -> None:
        """Red order row and the reason on its tooltip while the stage is failing."""
        fault = self._fault
        tag = self._tag("order")
        if not dpg.does_item_exist(tag):
            return
        theme = self._fault_theme if fault else self._idle_theme
        if theme is not None:
            dpg.bind_item_theme(tag, theme)
        if fault:
            self._set_tip("order", fault)

    def stamp(self) -> None:
        """WHEN arrival. Queue one held order, or arm the window and say so.

        The listener thread sends the queued order. Sending here would use the
        Redis client while that thread is blocked in the subscription read.
        """
        self._flash = 1.0
        with self._lock:
            if self._held is not None:
                self._pending.append(dict(self._held))
                self._clear_hold()
            else:
                self._armed_until = self._now() + ARM_SEC
                self._note = EMPTY_NOTE
        self._refresh_face()

    def _take_pending(self) -> list[dict[str, Any]]:
        with self._lock:
            pending = self._pending
            self._pending = []
            return pending

    def _flush_pending(self) -> None:
        """Send orders a WHEN released. Caller is the listener thread."""
        for fields in self._take_pending():
            if self._stop.is_set():
                return
            try:
                self._emit(fields)
            except Exception as exc:  # noqa: BLE001 — one bad order must not drop the next
                self._set_fault(
                    f"could not forward {fields.get('order_id') or 'order'} — {exc}",
                    exc,
                )
                if _is_connection_error(exc):
                    raise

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

    def _start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._listen, name="task-stage", daemon=True)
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
        if client is not None:
            _close_quietly(client)

    def _listen(self) -> None:
        """Hold the WORK subscription until shutdown.

        A lost connection or a failed subscribe is retried with a growing wait
        (``LISTEN_RETRY_SEC`` up to ``LISTEN_RETRY_MAX_SEC``). Each failure is
        shown on the face and in the canvas log; the first good subscribe
        clears it. An order published while the stage is between connections
        is refused by the sender (``WorkUndelivered``), not lost silently.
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
        """Forward each published reference. One bad message does not end the loop.

        ``shutdown`` sets the stop flag and joins this thread before it closes
        the pubsub. A read that still finds the socket closed is the pump
        leaving, not a bad order.
        """
        while not self._stop.is_set():
            # A WHEN during the previous read is sent before this one blocks.
            self._flush_pending()
            try:
                self._release_if_open()
            except Exception as exc:  # noqa: BLE001
                if self._stop.is_set():
                    return
                self._set_fault(f"could not forward held order — {exc}", exc)
                if _is_connection_error(exc):
                    raise
            try:
                batch = inbox.drain(timeout=0.2)
            except (ValueError, OSError) as exc:
                # ``FieldInbox.drain`` already drops a bad payload. What
                # reaches here is the socket. Shutdown closes it after the
                # listener is asked to stop; that read is not a fault. A
                # closed socket while the stage is still up is a lost link.
                if self._stop.is_set():
                    return
                if isinstance(exc, OSError) or _is_closed_io(exc):
                    raise
                self._set_fault(f"unreadable WORK signal — {exc}", exc)
                continue
            for fields in batch:
                key = str(fields.get("key") or "")
                if not key:
                    continue
                try:
                    self._forward(key)
                except Exception as exc:  # noqa: BLE001
                    if self._stop.is_set():
                        return
                    self._set_fault(f"could not forward {key} — {exc}", exc)
                    if _is_connection_error(exc):
                        raise
            self._flush_pending()

    def _set_fault(self, text: str, exc: BaseException | None = None) -> None:
        """Show (or clear, with empty text) what is wrong. Safe from any thread."""
        self._fault = text
        if text:
            log_fe_error("TaskStage", text, exc, instance=self._root_tag)
        else:
            clear_fe_error("TaskStage", instance=self._root_tag)

    def ensure_listen(self, timeout: float = 3.0) -> bool:
        return self._listening.wait(timeout)

    def _release_if_open(self) -> None:
        """Send a held order once WHEN is no longer cabled.

        The order arrived while the stage was holding for a pulse. Cutting
        that cable leaves nothing to fire, so the order goes out on the
        listener thread the way an uncabled stage sends on arrival.
        """
        with self._lock:
            if self._held is None or self._holds_for_when():
                return
            fields = self._held
            self._clear_hold()
        self._emit(fields)

    def _forward(self, key: str) -> None:
        if self._redis is None:
            return
        try:
            fields = work_wire.load_work(self._redis, key)
        except ValueError:
            return
        if str(fields.get("input_id") or "") != self._member_id:
            return
        self._consider(fields)

    def _consider(self, fields: Mapping[str, Any]) -> None:
        """Hold, release, or pass through. One WHEN yields at most one TASK."""
        with self._lock:
            if not self._holds_for_when():
                pending = self._held
                self._clear_hold()
                batch: list[Mapping[str, Any]] = []
                if pending is not None:
                    batch.append(pending)
                batch.append(fields)
            elif self._arm_open():
                self._clear_hold()
                batch = [fields]
            else:
                # A newer order replaces one that has not been sent.
                self._held = dict(fields)
                self._note = ""
                batch = []
        for item in batch:
            self._emit(item)

    def _emit(self, fields: Mapping[str, Any]) -> None:
        """Assemble the TASK from this order and the model cabled right now."""
        if self._redis is None:
            return
        inputs = connected_addressed_inputs(self._root_tag, "task")
        if not inputs:
            # The order was consumed from the channel; say so instead of
            # dropping it quietly. The hash stays for inspection.
            self._set_fault(
                f"no TASK input — order {fields.get('order_id') or 'order'} not forwarded"
            )
            return
        who = cable_field(connected_model(self._root_tag), "model")
        first, *rest = inputs
        payload = assemble_package(
            fields,
            who=who,
            where=str(first.get("graphtype") or ""),
            graphtype=str(first.get("graphtype") or ""),
        )
        if fields.get("order_id"):
            payload["order_id"] = fields["order_id"]
        missed: list[work_wire.WorkUndelivered] = []
        try:
            work_wire.dispatch_work(self._redis, first["input_id"], payload)
        except work_wire.WorkUndelivered as exc:
            missed.append(exc)
        for input in rest:
            extra = dict(payload)
            extra.pop("order_id", None)
            extra["where"] = str(input.get("graphtype") or "")
            extra["graphtype"] = str(input.get("graphtype") or "")
            try:
                work_wire.dispatch_work(self._redis, input["input_id"], extra)
            except work_wire.WorkUndelivered as exc:
                missed.append(exc)
        if missed:
            # A dead factory must not stop the other cabled factories, and it
            # must not look like a delivery.
            raise work_wire.WorkUndelivered(
                f"factory not listening — {', '.join(m.input_id for m in missed)} "
                f"missed order {fields.get('order_id') or 'order'}",
                order_id=missed[0].order_id,
                input_id=missed[0].input_id,
            )
        self._flash = 1.0
        self._set_fault("")

    def shutdown(self) -> None:
        self._stop.set()
        # Leave the pubsub open until the listener has exited. Closing it
        # first makes ``get_message`` raise on a closed file, and that used
        # to be logged as an unreadable WORK signal.
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._drop_connection()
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
