"""Host a node's model inside today's canvas, until the canvas is a viewer.

Graph runners project (#492), wave 3. A migrated node keeps its logic in one
place, its :class:`~samdesk_contracts.runner.model.NodeModel` (``<node>_model.py``,
no Dear PyGui). A graph runner hosts that model headless
(``samdesk_runtime.ModelHost``). Until the wave 5 cutover the canvas still runs
node logic, so the canvas hosts the **same** model class in-process through
this module, and the node's Dear PyGui half shrinks to a view.

- :class:`HostedModel` builds one member's model on a :class:`CanvasPort`, the
  :class:`~samdesk_contracts.runner.model.ModelPort` bridged to today's canvas
  cables (``samdesk_ui.cables.current_graph()``) and frame tick. It serves
  actions and view inputs (:meth:`HostedModel.call`) and calls the view's
  ``render(state)`` after anything changed.
- :class:`ModelView` is the base of a migrated node's view: it owns a
  ``HostedModel``, registers it with the canvas, renders ``state()`` into
  widgets, and turns widget input into :meth:`ModelView.request` calls.

Wave 4 replaces :class:`HostedModel` with a binding to the selected runner's
Redis snapshot (``RUNNER:MEMBER:<graph>:<member_id>``, ``member`` events,
``RUNNER:ACTION`` requests). A view that only uses ``render(state)``,
``request(name, **args)``, ``state()`` and ``parameters()`` keeps working
when that swap happens. ``source/contracts/redis/runner.md`` ("How a view
binds", "Hosting a model in the canvas until the cutover") is the contract.

How the port maps onto the canvas:

==============  ===============================================================
``write``       ``GraphBus.write`` on ``<prefix>::<pin>.out``. The latest value of
                every value output is written again each frame, as the old
                nodes did, so a board ``reset`` or graph switch cannot strand it.
``emit``        ``GraphBus.emit`` (WHEN).
``deliver``     ``GraphBus.deliver`` (JSON packet).
``dispatch``    ``samdesk_ui.cables.dispatch_to_connected_inputs`` (WORK hashes),
                or the ``dispatcher`` a view passed (same signature).
``forward``     ``samdesk_ui.cables.forward_to_connected_inputs`` (an arrived
                order passed on with its ``order_id``), or the ``forwarder`` a
                view passed (same signature).
``read``        ``GraphBus.read`` on ``<prefix>::<pin>.in``; ``None`` unconnected.
                Or the ``reader`` a view passed (``reader(tag_prefix, pin)``).
``changed``     Marks the state dirty; the view renders once, after the
                outermost call into the model returns.
``call_later``  A timer on the canvas frame clock (the sum of frame ``dt``), fired
                in :meth:`HostedModel.evaluate`. Each timer runs at its own due
                time, so a timer that re-arms itself fires as many times in a
                long frame as it would on the runner's scheduler.
``submit``      ``samdesk_contracts.offload``: ``fn`` on a worker, ``on_done`` /
                ``on_error`` on the frame thread at the next drain.
==============  ===============================================================

Inputs reach the model the way the headless bus delivers them: WHEN and JSON
inputs through ``bind_when`` / ``bind_json`` handlers, value inputs by
comparing each frame's ``GraphBus.read`` with the last value seen
(``on_value(pin, None)`` when the cable is cut), and again right before a WHEN
or a packet arrives and on :meth:`HostedModel.refresh_inputs`, so a value
written ahead of an event has reached the model, as on the headless bus.
:meth:`HostedModel.runner_owned` is the double-hosting check (runner.md,
"Boards"). ``tick_hz`` models get ``tick(dt)`` from the frame tick.

``address_sink`` models (Task Stage, Switch, #501) get ``on_address`` from a
:class:`~samdesk_ui.work_listener.WorkListener`: today's canvas WORK
subscription, one thread holding ``WORK:<member_id>``, which loads each hash
and delivers it at once (no frame snapshot to wait for). The listener stays
unsubscribed while a runner hosts the member (the passive-copy rule for sinks,
runner.md). A :class:`~samdesk_contracts.runner.canvas_copy.CanvasCopy` model
gets ``passive_probe`` (:meth:`HostedModel.passive_reason`) and ``io`` (the
view module), and its passive answer is refreshed every few seconds.

Threading: model hooks run on the canvas frame thread, as on the runner's loop
thread, except ``on_address``, which runs on the WORK listener thread. Every
call into the model holds the hosted model's lock, so hooks never overlap, as
on the runner. ``render`` runs only on the frame thread: a change made on the
listener thread is drawn at the next frame. ``observe(state)`` (no Dear
PyGui) runs after every change on whichever thread made it. Actions reach
:meth:`HostedModel.call` on the frame thread (the MCP server runs them through
``Engine.call_on_frame``).

No Dear PyGui here: this module and :class:`HostedModel` run under a fake
``GraphBus`` in headless tests (``tests/test_hosted_model.py``).
"""

from __future__ import annotations

import copy
import dataclasses
import heapq
import itertools
import json
import logging
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, ClassVar, Iterator, Mapping, Optional

from samdesk_contracts import offload
from samdesk_contracts.node_logging import clear_fe_error, log_fe_error
from samdesk_contracts.parameters import coerce_parameters
from samdesk_contracts.runner.canvas_copy import CanvasCopy
from samdesk_contracts.runner.kinds import (
    ADDRESSING_KINDS,
    BUS_PACKET,
    BUS_VALUE,
    BUS_WHEN,
    bus_class,
)
from samdesk_contracts.runner.model import ModelContext, NodeModel

from samdesk_ui.cables import (
    current_graph,
    current_graph_name,
    dispatch_to_connected_inputs,
    forward_to_connected_inputs,
    member_id_from_node,
    pin_tag,
)
from samdesk_ui.work_listener import WorkListener

log = logging.getLogger("samdesk.ui.hosted_model")

# A timer that re-arms itself with no delay would otherwise spin one frame forever.
MAX_TIMERS_PER_FRAME = 256

# How often a CanvasCopy model's passive answer is refreshed (on a worker).
PASSIVE_CHECK_SEC = 3.0

RenderFn = Callable[[dict[str, Any]], None]
FrameFn = Callable[[float], None]
ReportFn = Callable[[str, Optional[BaseException]], None]


def json_ready(value: Any) -> Any:
    """``value`` as it reads back from JSON (the headless bus stores values this way)."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    try:
        return json.loads(json.dumps(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"cable values must be JSON-ready: {exc}") from exc


def _copy(value: Any) -> Any:
    return copy.deepcopy(value) if isinstance(value, (dict, list)) else value


def runner_owns_graph(client: Any, graph: str) -> bool:
    """True when ``graph`` is in ``RUNNER:GRAPHS`` (the running set). False when unreadable."""
    from samdesk_contracts.runner.protocol import GRAPHS_KEY

    if client is None or not str(graph or "").strip():
        return False
    try:
        return bool(client.sismember(GRAPHS_KEY, str(graph).strip()))
    except Exception:  # noqa: BLE001 - Redis down: no runner can dispatch either
        return False


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


class Timer:
    """The handle :meth:`CanvasPort.call_later` returns. ``cancel()`` is idempotent."""

    __slots__ = ("when", "fn", "cancelled")

    def __init__(self, when: float, fn: Callable[[], None]) -> None:
        self.when = when
        self.fn = fn
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class CanvasPort:
    """A member's ``ModelPort`` on today's canvas ``GraphBus`` (see the module table)."""

    def __init__(self, hosted: "HostedModel") -> None:
        self._hosted = hosted

    def _tag(self, pin: str, role: str) -> str:
        return pin_tag(self._hosted.tag_prefix, pin, role)

    def _declared(self, pin: str, role: str) -> bool:
        return any(p.name == pin and p.role == role for p in self._hosted.model_cls.pins)

    # --- outputs ----------------------------------------------------------

    def write(self, pin: str, value: Any) -> None:
        value = json_ready(value)
        if value is None:
            self._hosted._outputs.pop(pin, None)
        else:
            self._hosted._outputs[pin] = value
        bus = current_graph()
        if bus is not None:
            bus.write(self._tag(pin, "out"), _copy(value))

    def emit(self, pin: str) -> None:
        emit = getattr(current_graph(), "emit", None)
        if callable(emit):
            emit(self._tag(pin, "out"))

    def deliver(self, pin: str, packet: Mapping[str, Any]) -> None:
        deliver = getattr(current_graph(), "deliver", None)
        if callable(deliver) and isinstance(packet, Mapping):
            deliver(self._tag(pin, "out"), json_ready(dict(packet)))

    def dispatch(self, pin: str, contract: Mapping[str, Any]) -> list[str]:
        # Raises WorkUnrouted / WorkUndelivered exactly as the canvas always has.
        dispatch = self._hosted.dispatcher or dispatch_to_connected_inputs
        return list(dispatch(self._hosted.redis(), self._hosted.tag_prefix, contract, pin=pin))

    def forward(self, pin: str, fields: Mapping[str, Any]) -> list[str]:
        forward = self._hosted.forwarder or forward_to_connected_inputs
        return list(
            forward(
                self._hosted.redis(),
                self._hosted.tag_prefix,
                dict(fields),
                pin=pin,
                sender=self._hosted.member_id,
            )
        )

    # --- inputs -----------------------------------------------------------

    def read(self, pin: str) -> Any:
        if not self._declared(pin, "in") and self._declared(pin, "out"):
            return _copy(self._hosted._outputs.get(pin))
        reader = self._hosted.reader
        if reader is not None:
            return _copy(reader(self._hosted.tag_prefix, pin))
        bus = current_graph()
        tag = self._tag(pin, "in")
        if bus is None or not bus.connected(tag):
            return None
        return _copy(bus.read(tag, None))

    def connected(self, pin: str) -> bool:
        bus = current_graph()
        if bus is None:
            return False
        if not self._declared(pin, "in") and self._declared(pin, "out"):
            outgoing = getattr(bus, "outgoing", None) or {}
            return bool(outgoing.get(self._tag(pin, "out")))
        return bool(bus.connected(self._tag(pin, "in")))

    # --- the rest ---------------------------------------------------------

    def changed(self) -> None:
        self._hosted._dirty = True

    def call_later(self, delay_sec: float, fn: Callable[[], None]) -> Timer:
        return self._hosted._arm(max(0.0, float(delay_sec)), fn)

    def submit(
        self,
        fn: Callable[[], Any],
        on_done: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[BaseException], None]] = None,
    ) -> None:
        self._hosted._submit(fn, on_done, on_error)


class HostedModel:
    """One member's model, hosted in this process on a :class:`CanvasPort`.

    Since #504 the canvas board never builds one: a view on the viewed graph
    gets a :class:`samdesk_ui.runner_view.RunnerBinding`. ``HostedModel`` is
    what a view built with no runner link gets (node previews, and the
    node-logic tests on the legacy local board until wave 5 moves them to the
    headless job). ``remote`` is ``False`` here.

    ``render(state)`` is called on the frame thread after anything changed:
    once after the outermost call into the model returns (an action, a cable
    input, a timer, a worker callback), and at the end of a frame. ``frame(dt)``
    runs first in every :meth:`evaluate`, for view-only work (animations,
    forwarding a widget edit that fired no callback).

    The model is built at once, so a view constructed with no board still
    answers its actions. :meth:`attach` registers it with the canvas, calls
    ``start()`` and, for an ``address_sink`` model, starts its WORK listener
    (:meth:`listen`); :meth:`close` stops the listener and calls ``stop()``.

    Options a view may pass, each routed through its own module so older tests
    that patch a name there still intercept it: ``dispatcher`` and
    ``forwarder`` (the canvas helpers' signatures), ``reader(tag_prefix, pin)``
    for value inputs, ``io`` (a ``CanvasCopy`` model's helper module),
    ``observe(state)`` (after every change, any thread, no Dear PyGui) and
    ``listen_report(text, exc)`` (the WORK listener's faults; ``""`` clears).
    """

    remote = False

    def __init__(
        self,
        model_cls: type[NodeModel],
        *,
        tag_prefix: str = "primary",
        parameters: Any = None,
        render: Optional[RenderFn] = None,
        frame: Optional[FrameFn] = None,
        redis_factory: Optional[Callable[[], Any]] = None,
        dispatcher: Optional[Callable[..., Any]] = None,
        forwarder: Optional[Callable[..., Any]] = None,
        reader: Optional[Callable[[str, str], Any]] = None,
        observe: Optional[RenderFn] = None,
        listen_report: Optional[ReportFn] = None,
        io: Any = None,
    ) -> None:
        self.model_cls = model_cls
        self._tag_prefix = str(tag_prefix)
        self._render = render
        self._frame = frame
        self._observe = observe
        self._redis_factory = redis_factory
        # ``dispatch_to_connected_inputs``'s signature; a view may route it
        # through its own module so a test that patches that name there still
        # intercepts the dispatch. ``None`` is the canvas helper itself.
        self.dispatcher = dispatcher
        # ``forward_to_connected_inputs``'s signature, likewise.
        self.forwarder = forwarder
        self.reader = reader
        self._listen_report = listen_report
        self.listen_fault = ""
        # Every call into the model holds this (the frame thread and the WORK
        # listener thread). Re-entrant: a hook may call back in.
        self._lock = threading.RLock()
        self._frame_thread: Optional[int] = None
        self._redis_lock = threading.Lock()
        self._passive_due = 0.0
        self._passive_busy = False
        self._skipped = 0.0
        self._redis_client: Any = None
        self._owned: tuple[float, bool] = (float("-inf"), False)
        self._clock = 0.0
        self._timers: list[tuple[float, int, Timer]] = []
        self._seq = itertools.count()
        self._outputs: dict[str, Any] = {}
        self._inputs: dict[str, Any] = {}
        self._depth = 0
        self._dirty = True
        self._tick_acc = 0.0
        self.started = False
        self.closed = False
        self.error = ""
        self.port = CanvasPort(self)
        from samdesk_contracts.supervisor_client import resolve_redis_url

        ctx = ModelContext(
            graph=current_graph_name(),
            member_id=member_id_from_node(self._tag_prefix),
            port=self.port,
            parameters=coerce_parameters(parameters),
            redis_url=resolve_redis_url(),
        )
        self.model: NodeModel = model_cls(ctx)
        if isinstance(self.model, CanvasCopy):
            self.model.io = io
            self.model.passive_probe = self.passive_reason
        self.listener: Optional[WorkListener] = None
        if model_cls.address_sink:
            self.listener = WorkListener(
                member_id=lambda: self.member_id,
                deliver=self.deliver_address,
                report=self._report_listen,
                redis_url=lambda: self.model.ctx.redis_url,
                owned=self.runner_owned,
                on_passive=self._apply_passive,
                # A host that injects its Redis (tests) gives the listener a client of it too.
                connect=(lambda _url: redis_factory()) if redis_factory is not None else None,
                name=f"{self.node_name}-work",
            )

    # --- identity ---------------------------------------------------------

    @property
    def node_name(self) -> str:
        return self.model_cls.node_name or self.model_cls.__name__

    @property
    def tag_prefix(self) -> str:
        return self._tag_prefix

    @tag_prefix.setter
    def tag_prefix(self, value: str) -> None:
        """The canvas hands the tag to ``build_ui`` after the view exists; the model's member id follows it."""
        self._tag_prefix = str(value)
        self.model.ctx = dataclasses.replace(
            self.model.ctx,
            member_id=member_id_from_node(self._tag_prefix),
            graph=current_graph_name() or self.model.ctx.graph,
        )

    @property
    def member_id(self) -> str:
        return str(self.model.ctx.member_id or "")

    @member_id.setter
    def member_id(self, value: str) -> None:
        """Set the member id alone (older tests build a view with no board)."""
        self.model.ctx = dataclasses.replace(self.model.ctx, member_id=str(value or ""))

    def address_pin(self) -> str:
        """The one addressing input (``address_sink`` models), or ``""``."""
        for pin in self.model_cls.pins:
            if pin.role == "in" and pin.kind in ADDRESSING_KINDS:
                return pin.name
        return ""

    def _pins(self, role: str, bus: str) -> list[str]:
        return [p.name for p in self.model_cls.pins if p.role == role and bus_class(p.kind) == bus]

    # --- what a view uses (a wave 4 runner binding offers the same) --------

    def state(self) -> dict[str, Any]:
        return dict(self.model.state())

    def parameters(self) -> dict[str, str]:
        """The live graph parameters (Capture writes these to the graph file)."""
        return self.model.parameters()

    def call(self, name: str, args: Optional[Mapping[str, Any]] = None) -> Any:
        """Run a public action or a view input by name. Errors propagate to the caller.

        ``ActionError`` (a ``ValueError``) for an unknown name or bad arguments;
        whatever the model method raises otherwise.
        """
        with self._entered():
            return self.model.call(name, args)

    def set_parameters(self, values: Mapping[str, Any]) -> dict[str, str]:
        with self._entered():
            return self.model.set_parameters(values)

    def poke(self, fn: Callable[[NodeModel], Any]) -> Any:
        """Run ``fn(model)`` as a call into the model (render follows). For previews and tests."""
        with self._entered():
            return fn(self.model)

    # --- canvas lifecycle --------------------------------------------------

    def attach(
        self,
        *,
        apply_zoom: Optional[Callable[[float], None]] = None,
        zoomable: Optional[list] = None,
        listen: bool = True,
    ) -> Callable[[], None]:
        """Register with the canvas (frame tick, WHEN and JSON inputs), then ``start()``.

        With ``listen`` an ``address_sink`` model's WORK listener starts too
        (a view that starts it itself passes ``False``). Returns the close
        callable the canvas keeps as the node's user data.
        """
        self._frame_thread = threading.get_ident()
        bus = current_graph()
        key = self._tag_prefix
        if bus is not None:
            bus.attach(key, evaluate=self.evaluate, apply_zoom=apply_zoom, zoomable=zoomable)
            self._bind_inputs(bus)
        self.start()
        if listen:
            self.listen()

        def close() -> None:
            self.close()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def _bind_inputs(self, bus: Any) -> None:
        # On the headless bus a value written before a WHEN or a packet has
        # already reached the model when that event arrives. The canvas reads
        # value inputs once a frame, so catch them up first.
        bind_when = getattr(bus, "bind_when", None)
        if callable(bind_when):
            for pin in self._pins("in", BUS_WHEN):
                bind_when(
                    pin_tag(self._tag_prefix, pin, "in"),
                    lambda pin=pin: self._guard(f"on_when({pin!r})", self._when_arrived, pin),
                )
        bind_json = getattr(bus, "bind_json", None)
        if callable(bind_json):
            for pin in self._pins("in", BUS_PACKET):
                bind_json(
                    pin_tag(self._tag_prefix, pin, "in"),
                    lambda packet, pin=pin: self._guard(
                        f"on_value({pin!r})", self._packet_arrived, pin, json_ready(packet)
                    ),
                )

    def _when_arrived(self, pin: str) -> None:
        self._poll_inputs()
        self.model.on_when(pin)

    def _packet_arrived(self, pin: str, packet: Any) -> None:
        self._poll_inputs()
        self.model.on_value(pin, packet)

    def refresh_inputs(self) -> None:
        """Read the value inputs now, not at the next frame.

        A view calls this before forwarding a press, so a cable seated this
        frame counts, as it would on the headless bus.
        """
        self._guard("refresh inputs", self._poll_inputs)

    def runner_owned(self, *, max_age: float = 1.0) -> bool:
        """True while this member's graph is in the Supervisor's running set.

        The double-hosting rule (runner.md, "Boards"): until the cutover a
        graph in ``RUNNER:GRAPHS`` also runs in a graph runner, so a canvas
        copy that would act outside the graph (claim, dispatch, launch) stays
        passive. The answer is kept ``max_age`` seconds. No graph name, or a
        Redis that cannot be read, is not owned: without Redis neither copy
        can dispatch.
        """
        now = time.monotonic()
        at, owned = self._owned
        if now - at < max_age:
            return owned
        graph = self._graph()
        owned = bool(graph) and runner_owns_graph(self.redis(), graph)
        self._owned = (now, owned)
        return owned

    def remember_owned(self, owned: bool) -> None:
        """Store an answer read off the frame thread (a view's periodic check)."""
        self._owned = (time.monotonic(), bool(owned))

    def _graph(self) -> str:
        return current_graph_name() or str(self.model.ctx.graph or "")

    def passive_reason(self) -> str:
        """``passive_probe`` of a ``CanvasCopy`` model: the reason it must not act, or ``""``."""
        if not isinstance(self.model, CanvasCopy) or not self.runner_owned():
            return ""
        return self.model.passive_reason(self._graph())

    def _apply_passive(self, owned: bool) -> None:
        """Hand the model a passive answer (the listener's, or the periodic check's)."""
        if not isinstance(self.model, CanvasCopy):
            return
        reason = self.model.passive_reason(self._graph()) if owned else ""
        if reason != self.model.passive:
            self._guard("set_passive", self.model.set_passive, reason)

    def _watch_passive(self) -> None:
        """Refresh a ``CanvasCopy`` model's passive answer every few seconds, on a worker."""
        if not isinstance(self.model, CanvasCopy):
            return
        graph = current_graph_name()
        if not graph:
            if self.model.passive:
                self._guard("set_passive", self.model.set_passive, "")
            return
        now = time.monotonic()
        if self._passive_busy or now < self._passive_due:
            return
        self._passive_busy = True
        self._passive_due = now + PASSIVE_CHECK_SEC
        try:
            client = self.redis()
        except Exception:  # noqa: BLE001 - no client: not owned (runner.md)
            self._passive_busy = False
            return

        def done(owned: bool) -> None:
            self._passive_busy = False
            if self.closed:
                return
            self.remember_owned(owned)
            self._apply_passive(owned)

        def failed(_exc: BaseException) -> None:
            self._passive_busy = False

        offload.submit(
            lambda: runner_owns_graph(client, graph),
            on_done=done,
            on_error=failed,
            name=f"{self.node_name}.runner_owned",
        )

    # --- address_sink -------------------------------------------------------

    def listen(self) -> None:
        """Start the WORK listener of an ``address_sink`` model (idempotent)."""
        if self.listener is not None and not self.closed:
            self.listener.start()

    def deliver_address(self, fields: Mapping[str, Any]) -> None:
        """``on_address`` with a ``WORK`` hash, now, on the calling thread (under the lock)."""
        pin = self.address_pin()
        self._guard(f"on_address({pin!r})", self.model.on_address, pin, dict(fields))

    def _report_listen(self, text: str, exc: Optional[BaseException]) -> None:
        if self._listen_report is not None:
            self._listen_report(text, exc)
            return
        self.listen_fault = text
        if text:
            log_fe_error(self.node_name, text, exc, instance=self._tag_prefix)
        else:
            clear_fe_error(self.node_name, instance=self._tag_prefix)

    def start(self) -> None:
        if self.started or self.closed:
            return
        self.started = True
        self._dirty = True
        self._guard("start()", self.model.start)

    def close(self) -> None:
        """Stop the WORK listener, ``stop()`` the model, drop its timers. Idempotent; renders nothing after."""
        if self.listener is not None:
            # Outside the lock: the listener thread may be waiting for it.
            self.listener.close()
        if self.closed:
            return
        if self.started:
            self._guard("stop()", self.model.stop)
        self.closed = True
        for _, _, timer in self._timers:
            timer.cancel()
        self._timers.clear()
        client, self._redis_client = self._redis_client, None
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - closing is best effort
                pass

    def evaluate(self, dt: float) -> None:
        """One canvas frame: view frame hook, due timers, value inputs, tick, outputs, render."""
        if self.closed:
            return
        self._frame_thread = threading.get_ident()
        dt = max(0.0, float(dt)) + self._skipped
        # The WORK listener thread may be inside the model (a forward waiting
        # on Redis). Do not hold the canvas frame for it: this member catches
        # up, with the time it missed, next frame.
        if not self._lock.acquire(blocking=False):
            self._skipped = dt
            return
        self._skipped = 0.0
        try:
            self._evaluate(dt)
        finally:
            self._lock.release()

    def _evaluate(self, dt: float) -> None:
        dt = max(0.0, float(dt))
        self._watch_passive()
        if self._frame is not None:
            self._guard("view frame", self._frame, dt)
        target = self._clock + dt
        self._fire_timers(target)
        self._clock = target
        self._poll_inputs()
        hz = float(self.model_cls.tick_hz or 0.0)
        if hz > 0 and self.started:
            self._tick_acc += dt
            if self._tick_acc >= 1.0 / hz:
                elapsed, self._tick_acc = self._tick_acc, 0.0
                self._guard("tick()", self.model.tick, elapsed)
        bus = current_graph()
        if bus is not None:
            for pin, value in list(self._outputs.items()):
                bus.write(pin_tag(self._tag_prefix, pin, "out"), _copy(value))
        self._flush()

    # --- plumbing ---------------------------------------------------------

    @contextmanager
    def _entered(self) -> Iterator[None]:
        with self._lock:
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
                if self._depth == 0:
                    self._flush()

    def _guard(self, where: str, fn: Callable[..., Any], *args: Any) -> None:
        if self.closed:
            return
        try:
            with self._entered():
                fn(*args)
        except Exception as exc:  # noqa: BLE001 - a model bug must not stop the frame
            self._report(where, exc)

    def _report(self, where: str, exc: BaseException) -> None:
        self.error = f"{where} raised {_describe(exc)}"
        log.error("%s %s: %s", self.node_name, self._tag_prefix, self.error, exc_info=exc)
        log_fe_error(self.node_name, self.error, exc, instance=self._tag_prefix)

    def _on_frame_thread(self) -> bool:
        frame = self._frame_thread
        return frame is None or frame == threading.get_ident()

    def _flush(self) -> None:
        if not self._dirty or self.closed:
            return
        self._dirty = False
        if self._render is None and self._observe is None:
            return
        try:
            state = self.state()
        except Exception as exc:  # noqa: BLE001
            self._report("state()", exc)
            return
        if self._observe is not None:
            try:
                self._observe(state)
            except Exception as exc:  # noqa: BLE001
                self._report("observe", exc)
        if self._render is None:
            return
        if not self._on_frame_thread():
            # Drawn by the frame thread at its next flush.
            self._dirty = True
            return
        try:
            self._render(state)
        except Exception as exc:  # noqa: BLE001
            self._report("render", exc)

    def _arm(self, delay: float, fn: Callable[[], None]) -> Timer:
        timer = Timer(self._clock + delay, fn)
        heapq.heappush(self._timers, (timer.when, next(self._seq), timer))
        return timer

    def _fire_timers(self, target: float) -> None:
        fired = 0
        while self._timers and self._timers[0][0] <= target and fired < MAX_TIMERS_PER_FRAME:
            when, _, timer = heapq.heappop(self._timers)
            if timer.cancelled:
                continue
            fired += 1
            self._clock = max(self._clock, when)
            self._guard(f"timer {getattr(timer.fn, '__name__', 'fn')}", timer.fn)
            if self.closed:
                return

    def _poll_inputs(self) -> None:
        pins = self._pins("in", BUS_VALUE)
        if not pins:
            return
        for pin in pins:
            try:
                value = json_ready(self.port.read(pin))
            except ValueError:
                value = None
            if value != self._inputs.get(pin):
                self._inputs[pin] = value
                self._guard(f"on_value({pin!r})", self.model.on_value, pin, _copy(value))

    def _submit(
        self,
        fn: Callable[[], Any],
        on_done: Optional[Callable[[Any], None]],
        on_error: Optional[Callable[[BaseException], None]],
    ) -> None:
        name = getattr(fn, "__name__", "fn")

        def done(result: Any) -> None:
            if on_done is not None:
                self._guard(f"on_done of {name}", on_done, result)

        def failed(exc: BaseException) -> None:
            if self.closed:
                return
            if on_error is not None:
                self._guard(f"on_error of {name}", on_error, exc)
            else:
                self._report(f"worker {name}", exc)

        offload.submit(fn, on_done=done, on_error=failed, name=f"{self.node_name}.{name}")

    def redis(self) -> Any:
        """A Redis client for ``dispatch`` and ``forward`` (created on first use, on any thread)."""
        with self._redis_lock:
            if self._redis_client is None:
                if self._redis_factory is not None:
                    self._redis_client = self._redis_factory()
                else:
                    from samdesk_contracts.supervisor_client import redis_connect

                    self._redis_client = redis_connect(self.model.ctx.redis_url)
            return self._redis_client


class ModelView:
    """Base of a migrated node's Dear PyGui half: render ``state``, forward input.

    Subclasses set ``model_class``, build widgets in ``build_ui`` (setting
    ``self._root_tag`` first and calling :meth:`attach` last), and override:

    - :meth:`render` ``(state)``: put the model's state on the widgets. Check
      ``dpg.does_item_exist`` (it may run before the widgets exist). Keep what
      was last drawn to skip unchanged work.
    - :meth:`frame` ``(dt)``: view-only motion (a flash decaying) and, where a
      widget can change without a callback, forwarding that edit.
    - :meth:`shutdown`: delete what the view made (themes, handler
      registries), then call ``super().shutdown()``.

    Widget callbacks call :meth:`request` with a public action or a view input
    name. They never change the model's state directly.
    """

    model_class: ClassVar[type[NodeModel]]

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        from samdesk_ui import layout
        from samdesk_ui.runner_view import RunnerBinding, current_link

        self._layout = layout.LayoutScope()
        link = current_link()
        if link is not None:
            # The canvas views a runner (#504): the model runs there, not here.
            self.hosted: Any = RunnerBinding(
                self.model_class,
                link=link,
                parameters=parameters,
                render=self.render,
                frame=self.frame,
                **self._hosted_options(),
            )
            return
        # No runner viewed: previews (``node_preview.py``) and the node-logic
        # tests that build a view alone host the model here (deleted in wave 5).
        self.hosted = HostedModel(
            self.model_class,
            parameters=parameters,
            render=self.render,
            frame=self.frame,
            **self._hosted_options(),
        )

    @property
    def remote(self) -> bool:
        """True when this view is bound to a graph runner (the canvas is a viewer)."""
        return bool(getattr(self.hosted, "remote", False))

    def _hosted_options(self) -> dict[str, Any]:
        """Extra :class:`HostedModel` arguments (``dispatcher``, ``forwarder``, ``reader``, ``observe``, ...)."""
        return {}

    @property
    def model(self) -> NodeModel:
        return self.hosted.model

    @property
    def _root_tag(self) -> str:
        return self.hosted.tag_prefix

    @_root_tag.setter
    def _root_tag(self, value: str) -> None:
        self.hosted.tag_prefix = value

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    # --- binding ----------------------------------------------------------

    def attach(self) -> Callable[[], None]:
        """Register the hosted model with the canvas; returns the node's close callable.

        An ``address_sink`` model's WORK listener starts through :meth:`listen`.
        """
        closer = self.hosted.attach(
            apply_zoom=self._apply_zoom, zoomable=self.zoomable_items(), listen=False
        )
        self.listen()

        def close() -> None:
            self.shutdown()
            closer()

        return close

    def listen(self) -> None:
        """Start the WORK listener (``address_sink`` models). A view may override."""
        self.hosted.listen()

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def _apply_zoom(self, zoom: float) -> None:
        self._layout.apply_zoom(zoom)

    def evaluate(self, dt: float) -> None:
        self.hosted.evaluate(dt)

    def state(self) -> dict[str, Any]:
        return self.hosted.state()

    def request(self, action: str, /, **args: Any) -> Any:
        """An action request: a public action or a view input, by name, with JSON-ready arguments."""
        return self.hosted.call(action, args)

    # --- overrides --------------------------------------------------------

    def render(self, state: dict[str, Any]) -> None:
        """Draw ``state``. Called after every change (see :class:`HostedModel`)."""

    def frame(self, dt: float) -> None:
        """Per-frame view work, before the model's timers run."""

    def shutdown(self) -> None:
        self.hosted.close()
