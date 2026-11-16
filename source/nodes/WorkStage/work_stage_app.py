"""Work stage — who, what, when, and why leave as a package for a factory.

The rows read when, model, and ticket. Each row keeps the card's measure
and a hover tooltip, with no button face, no hover highlight, and no click.
Who arrives on MODEL. The WHEN cable is the clock; the package field stays ``now``.
What and why arrive together on WHATWHY: the repo and the request
Ticket Dispatcher and Merge Resolver publish. The stage has no gh sink. WHERE
names the factory, which is the computer the files are edited on. That
factory receives the whole package. An empty MODEL pin is not a model: the
package is not forwarded, and the ticket row says no model is selected.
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
from samdesk_ui import layout
from samdesk_ui.cables import (
    add_model_pin,
    add_whatwhy_pin,
    add_where_pin,
    add_when_pin,
    connected_addressed_sinks,
    connected_model,
    current_graph,
    member_id_from_node,
)
from samdesk_contracts.chrome import GATE, PAPER, STATUS_FAIL, costume_for
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.signal import FieldInbox

WHEN_NOW = "now"

# Face words. The package fields stay who / what / when / where / why.
FACE_ROWS = (
    ("when", "when", "a pulse starts the stage"),
    ("model", "model", "model on the cable"),
    ("ticket", "ticket", "request and repo"),
)
TICKET_TIP = "request and repo"

# The listener reconnects until shutdown. The wait doubles up to the cap.
LISTEN_RETRY_SEC = 0.5
LISTEN_RETRY_MAX_SEC = 8.0

# Fallback before a font is loaded. build_ui measures the live face.
DEFAULT_WIDTH = layout.label_control_width(11 * 9) + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = 3 * layout.ROW_H + 2 * layout.ITEM_SPACING[1] + 2 * layout.NODE_PADDING[1]

_LIVE: dict[str, "WorkStage"] = {}
_CLEAR = (0, 0, 0, 0)


def _is_connection_error(exc: BaseException) -> bool:
    """A lost Redis link, as opposed to a bad order."""
    return isinstance(
        exc,
        (redis.exceptions.ConnectionError, redis.exceptions.TimeoutError, OSError),
    )


def _close_quietly(client: Any) -> None:
    closer = getattr(client, "close", None)
    if callable(closer):
        try:
            closer()
        except Exception:  # noqa: BLE001
            pass


def face_width() -> int:
    """Row width. The longest whole line, not the 160px token."""
    costume = costume_for("WorkStage")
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
        self._fault_theme = None
        # What the listener thread last failed at. Empty is healthy. The UI
        # thread paints it on the ticket row.
        self._fault = ""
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
        self._fault_theme = self._flat_theme(STATUS_FAIL)

        pins = (
            add_when_pin(
                tag_prefix,
                role="in",
                node="WorkStage",
                on_pulse=self.stamp,
                caption="",
            ),
            add_model_pin(tag_prefix, role="in", node="WorkStage", caption=""),
            add_whatwhy_pin(tag_prefix, role="in", node="WorkStage", caption=""),
        )
        where_pin = add_where_pin(tag_prefix, role="out", node="WorkStage", caption="")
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
        self._paint_fault()

    def _paint_fault(self) -> None:
        """Red ticket row and the reason on its tooltip while the stage is failing."""
        fault = self._fault
        tag = self._tag("ticket")
        if not dpg.does_item_exist(tag):
            return
        theme = self._fault_theme if fault else self._idle_theme
        if theme is not None:
            dpg.bind_item_theme(tag, theme)
        self._set_tip("ticket", fault or TICKET_TIP)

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
                    if _is_connection_error(exc):
                        raise

    def _set_fault(self, text: str, exc: BaseException | None = None) -> None:
        """Show (or clear, with empty text) what is wrong. Safe from any thread."""
        self._fault = text
        if text:
            log_fe_error("WorkStage", text, exc, instance=self._root_tag)
        else:
            clear_fe_error("WorkStage", instance=self._root_tag)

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
            # The order was consumed from the channel; say so instead of
            # dropping it quietly. The hash stays for inspection.
            self._set_fault(
                f"no WHERE sink — order {fields.get('order_id') or key} not forwarded"
            )
            return
        who = connected_model(self._root_tag)
        if not who:
            # Nothing selected on the model node. Do not forward: the factory
            # would otherwise launch with its "auto" model.
            self._set_fault(
                f"no model selected — order {fields.get('order_id') or key} not forwarded"
            )
            return
        first, *rest = sinks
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
            work_wire.dispatch_work(self._redis, first["sink_id"], payload)
        except work_wire.WorkUndelivered as exc:
            missed.append(exc)
        for sink in rest:
            extra = dict(payload)
            extra.pop("order_id", None)
            extra["where"] = str(sink.get("graphtype") or "")
            extra["graphtype"] = str(sink.get("graphtype") or "")
            try:
                work_wire.dispatch_work(self._redis, sink["sink_id"], extra)
            except work_wire.WorkUndelivered as exc:
                missed.append(exc)
        if missed:
            # A dead factory must not stop the other cabled factories, and it
            # must not look like a delivery.
            raise work_wire.WorkUndelivered(
                f"factory not listening — {', '.join(m.sink_id for m in missed)} "
                f"missed order {fields.get('order_id') or key}",
                order_id=missed[0].order_id,
                sink_id=missed[0].sink_id,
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
