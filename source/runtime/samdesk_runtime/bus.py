"""The headless cable bus: a graph's cables with no display.

``source/contracts/redis/runner.md`` ("Cables on the headless bus") is the
specification. Kinds and their bus classes come from
``samdesk_contracts.runner.kinds``; the cable rules are the canvas's
(``samdesk_canvas.board.cables``):

- A cable joins an output and an input of the same kind (``kinds_compatible``).
  A legacy saved kind is seated on its live kind (``canonical_kind``).
- A non-addressing input takes one cable; a new one replaces it.
- An addressing pair (same output pin, same input pin) is cabled once.

How each bus class travels:

``value``
    The output keeps its latest value (JSON-ready; tuples become lists, as
    they would in ``outputs``). A write that changes it calls
    ``on_value(pin, value)`` on every sink. A new cable calls it once with
    the current value when there is one. A cut cable calls it with ``None``.
    Replacing an input's cable is not a cut: the sink sees the new value (or
    ``None`` when the new output has none and the old one had a value).
``packet``
    ``deliver`` stores the packet (``event``, ``delivery``, ``body``) and calls
    ``on_value`` on each sink with its own copy. No ``delivery``: dropped. A
    new cable does not replay the packet; ``read`` returns it. A cut calls
    ``on_value(pin, None)``.
``when``
    ``emit`` calls ``on_when(pin)`` on each sink at once. Re-entry on the same
    output within one cascade is ignored, as on the canvas (``deliver`` has the
    same guard).
``address``
    No value. ``dispatch`` posts one ``WORK:<order_id>`` hash per cabled sink
    and PUBLISHes it on ``WORK:<sink member_id>`` through
    ``samdesk_contracts.wire.work.dispatch_to_inputs``, the helper the canvas's
    ``dispatch_to_connected_inputs`` also uses, so both stamp ``graphtype``
    (the sink's node name), ``graph``, ``output_id`` and ``order_id`` alike.
    ``forward`` passes an order that arrived (Task Stage, Switch) on through
    ``wire.work.forward_to_inputs``, as the canvas's
    ``forward_to_connected_inputs`` does: the hash keeps its ``order_id``.

Delivery is synchronous and in call order (runner.md, "Order"): a model that
writes values and then emits WHEN has delivered the values to every sink
before any WHEN handler runs. A sink hook that raises is reported through
:attr:`HeadlessBus.on_error` and the remaining sinks still get the call.

A member registered without pin declarations (``pins=None``: its node has no
model, or its model failed to build) still holds cables, trusting the kind
in the connection record, so a back-end-only node stays addressable. It
receives nothing.

Everything here runs on the scheduler's loop thread. With a scheduler, a
port call from another thread raises ``RuntimeError``.
"""

from __future__ import annotations

import copy
import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Collection, Iterable, Mapping, Optional

from samdesk_contracts.actions import PinSpec
from samdesk_contracts.runner.kinds import (
    BUS_ADDRESS,
    BUS_PACKET,
    BUS_VALUE,
    BUS_WHEN,
    bus_class,
    kinds_compatible,
)
from samdesk_contracts.runner.protocol import (
    E_BAD_REQUEST,
    E_CONFLICT,
    E_UNKNOWN_MEMBER,
    ProtocolError,
    check_connection,
    check_member_id,
)
from samdesk_contracts.wire.work import dispatch_to_inputs, forward_to_inputs

from samdesk_runtime.errors import RunnerError

if TYPE_CHECKING:  # pragma: no cover
    from samdesk_runtime.scheduler import Handle, Scheduler

log = logging.getLogger("samdesk.runtime.bus")

Endpoint = tuple[str, str]  # (member_id, pin name)


@dataclass(frozen=True)
class Cable:
    """One seated cable: output ``src`` → input ``dst`` of one live kind."""

    src_member: str
    src_pin: str
    dst_member: str
    dst_pin: str
    kind: str

    @property
    def src(self) -> Endpoint:
        return (self.src_member, self.src_pin)

    @property
    def dst(self) -> Endpoint:
        return (self.dst_member, self.dst_pin)

    @property
    def bus(self) -> str:
        return bus_class(self.kind)

    def record(self) -> dict[str, Any]:
        """The connection in graph-file shape."""
        return {
            "src": {"member_id": self.src_member, "name": self.src_pin, "role": "out"},
            "dst": {"member_id": self.dst_member, "name": self.dst_pin, "role": "in"},
            "kind": self.kind,
        }

    @classmethod
    def from_record(cls, connection: Mapping[str, Any]) -> "Cable":
        """Parse a graph-file connection (legacy kinds seated). Raises ``RunnerError`` (bad_request)."""
        try:
            conn = check_connection(connection)
        except ProtocolError as exc:
            raise RunnerError(E_BAD_REQUEST, str(exc)) from exc
        return cls(
            conn["src"]["member_id"],
            conn["src"]["name"],
            conn["dst"]["member_id"],
            conn["dst"]["name"],
            conn["kind"],
        )


def json_ready(value: Any) -> Any:
    """``value`` as it reads back from JSON. Raises ``ValueError`` when it is not JSON-ready."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    try:
        return json.loads(json.dumps(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"cable values must be JSON-ready: {exc}") from exc


def _copy(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return copy.deepcopy(value)
    return value


class _Member:
    __slots__ = ("member_id", "node_name", "pins", "sink", "port")

    def __init__(self, member_id: str, node_name: str, pins: Optional[Iterable[PinSpec]]) -> None:
        self.member_id = member_id
        self.node_name = node_name
        self.pins: Optional[dict[tuple[str, str], PinSpec]] = None
        if pins is not None:
            self.pins = {(p.name, p.role): p for p in pins}
        self.sink: Any = None
        self.port: Optional[MemberPort] = None

    def pin(self, name: str, role: str) -> Optional[PinSpec]:
        if self.pins is None:
            return None
        return self.pins.get((name, role))


ErrorHook = Callable[[str, str, BaseException], None]


def _log_hook_error(member_id: str, where: str, exc: BaseException) -> None:
    log.error("%s %s raised %s: %s", member_id, where, type(exc).__name__, exc, exc_info=exc)


class HeadlessBus:
    """A graph's members, cables, and output values, with no display.

    Hooks (set by the host or the runner; all run on the loop thread):

    - ``on_output(member_id, pin, value)``: a value or packet output changed
      (publish ``outputs``).
    - ``on_when(member_id, pin)``: a WHEN output fired (the ``when`` event).
    - ``on_changed(member_id)``: the model called ``changed()``.
    - ``on_error(member_id, where, exc)``: a sink hook, timer, or worker
      callback of that member raised.
    """

    def __init__(
        self,
        graph: str,
        *,
        scheduler: Optional["Scheduler"] = None,
        redis: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.graph = graph
        self.scheduler = scheduler
        if redis is None and scheduler is not None and scheduler.has_redis:
            redis = scheduler.redis
        self._redis = redis
        self._members: dict[str, _Member] = {}
        self._cables: dict[Cable, None] = {}  # insertion-ordered set
        self._incoming: dict[Endpoint, list[Cable]] = {}
        self._outgoing: dict[Endpoint, list[Cable]] = {}
        self._values: dict[Endpoint, Any] = {}
        self._emitting: set[Endpoint] = set()
        self.on_output: Optional[Callable[[str, str, Any], None]] = None
        self.on_when: Optional[Callable[[str, str], None]] = None
        self.on_changed: Optional[Callable[[str], None]] = None
        self.on_error: ErrorHook = _log_hook_error

    # --- members ----------------------------------------------------------

    def add_member(
        self, member_id: str, node_name: str, pins: Optional[Iterable[PinSpec]] = None
    ) -> "MemberPort":
        """Register a member and return its port. ``pins=None``: undeclared (no model)."""
        try:
            member_id = check_member_id(member_id)
        except ProtocolError as exc:
            raise RunnerError(E_BAD_REQUEST, str(exc)) from exc
        if member_id in self._members:
            raise RunnerError(E_CONFLICT, f"member {member_id} already exists")
        member = _Member(member_id, str(node_name or ""), pins)
        self._members[member_id] = member
        member.port = MemberPort(self, member_id)
        return member.port

    def redeclare(
        self, member_id: str, pins: Optional[Iterable[PinSpec]]
    ) -> tuple["MemberPort", list[Cable]]:
        """New pins for a member (a reload): close its port, open a new one, cut cables that no longer fit.

        Returns the new port and the cables cut. Output values of pins that
        are still declared with the same kind are kept, so sinks see no change.
        """
        member = self._member(member_id)
        old = member.port
        if old is not None:
            old.close()
        member.sink = None
        member.pins = None if pins is None else {(p.name, p.role): p for p in pins}
        cut: list[Cable] = []
        for cable in list(self._cables):
            if cable.src_member == member_id:
                pin = member.pin(cable.src_pin, "out")
                if member.pins is not None and (pin is None or pin.kind != cable.kind):
                    cut.append(cable)
            elif cable.dst_member == member_id:
                pin = member.pin(cable.dst_pin, "in")
                if member.pins is not None and (pin is None or pin.kind != cable.kind):
                    cut.append(cable)
        for cable in cut:
            self._cut(cable, notify=True)
        if member.pins is not None:
            for (mid, pin_name) in list(self._values):
                if mid == member_id:
                    spec = member.pin(pin_name, "out")
                    if spec is None or bus_class(spec.kind) not in (BUS_VALUE, BUS_PACKET):
                        self._values.pop((mid, pin_name), None)
        member.port = MemberPort(self, member_id)
        return member.port, cut

    def set_sink(self, member_id: str, sink: Any) -> None:
        """The object that receives ``on_value`` / ``on_when`` for this member (its model), or ``None``."""
        self._member(member_id).sink = sink

    def remove_member(self, member_id: str) -> list[Cable]:
        """Cut every cable of the member, drop its values, close its port. Returns the cables cut."""
        member = self._member(member_id)
        member.sink = None
        cut = [c for c in self._cables if member_id in (c.src_member, c.dst_member)]
        for cable in cut:
            self._cut(cable, notify=True)
        for key in [k for k in self._values if k[0] == member_id]:
            del self._values[key]
        if member.port is not None:
            member.port.close()
        del self._members[member_id]
        return cut

    def has_member(self, member_id: str) -> bool:
        return member_id in self._members

    def member_ids(self) -> list[str]:
        return list(self._members)

    def node_name(self, member_id: str) -> str:
        return self._member(member_id).node_name

    def port(self, member_id: str) -> "MemberPort":
        port = self._member(member_id).port
        assert port is not None
        return port

    def _member(self, member_id: str) -> _Member:
        member = self._members.get(member_id)
        if member is None:
            raise RunnerError(E_UNKNOWN_MEMBER, f"no member {member_id!r} in graph {self.graph!r}")
        return member

    # --- cables -----------------------------------------------------------

    def cables(self) -> list[Cable]:
        return list(self._cables)

    def records(self) -> list[dict[str, Any]]:
        """Every cable in graph-file shape, in the order they were seated."""
        return [cable.record() for cable in self._cables]

    def _end_kind(self, member: _Member, pin: str, role: str, kind: str) -> str:
        if member.pins is None:
            return kind  # undeclared member: trust the record
        spec = member.pin(pin, role)
        if spec is None:
            raise RunnerError(
                E_CONFLICT,
                f"{member.node_name or member.member_id} has no {role} pin {pin!r}",
            )
        return spec.kind

    def _check_live(self, member: _Member, pin: str, role: str) -> None:
        """Refuse a cable to a parked cable-multiplexer pin, as the canvas does.

        The member's model answers (``NodeModel.pin_live``, which follows its
        live position); with no model yet, the declared ``PinSpec.live``.
        """
        spec = member.pin(pin, role)
        if spec is None:
            return  # undeclared member: trust the record
        answer = getattr(member.sink, "pin_live", None)
        try:
            live = bool(answer(pin, role)) if callable(answer) else bool(spec.live)
        except Exception as exc:  # noqa: BLE001 - a model bug refuses the cable, not the bus
            raise RunnerError(E_CONFLICT, f"{member.node_name}.{pin}: pin_live raised {exc}") from exc
        if not live:
            raise RunnerError(
                E_CONFLICT,
                f"{member.node_name or member.member_id}.{pin} is a parked multiplexer "
                f"{'output' if role == 'out' else 'input'}; step the ring to it first",
            )

    def connect(self, connection: Mapping[str, Any] | Cable) -> bool:
        """Seat a cable. Returns False when it was already there. Raises ``RunnerError``.

        A cable to a parked multiplexer pin (``pin_live`` false) is refused.
        """
        cable = connection if isinstance(connection, Cable) else Cable.from_record(connection)
        src = self._member(cable.src_member)
        dst = self._member(cable.dst_member)
        src_kind = self._end_kind(src, cable.src_pin, "out", cable.kind)
        dst_kind = self._end_kind(dst, cable.dst_pin, "in", cable.kind)
        if not (kinds_compatible(src_kind, dst_kind) and src_kind == cable.kind):
            raise RunnerError(
                E_CONFLICT,
                f"{src_kind} cannot feed a {dst_kind} pin "
                f"({cable.src_member}.{cable.src_pin} → {cable.dst_member}.{cable.dst_pin})",
            )
        self._check_live(src, cable.src_pin, "out")
        self._check_live(dst, cable.dst_pin, "in")
        if cable in self._cables:
            return False
        bus = cable.bus
        before: Any = None
        replaced = False
        if bus != BUS_ADDRESS:
            for old in list(self._incoming.get(cable.dst, ())):
                before = self._source_value(old)
                self._cut(old, notify=False)
                replaced = True
        self._cables[cable] = None
        self._incoming.setdefault(cable.dst, []).append(cable)
        self._outgoing.setdefault(cable.src, []).append(cable)
        if bus == BUS_VALUE:
            value = self._values.get(cable.src)
            if value is not None:
                self._call(dst, "on_value", cable.dst_pin, _copy(value))
            elif replaced and before is not None:
                self._call(dst, "on_value", cable.dst_pin, None)
        elif bus == BUS_PACKET and replaced and before is not None and cable.src not in self._values:
            self._call(dst, "on_value", cable.dst_pin, None)
        return True

    def disconnect(self, connection: Mapping[str, Any] | Cable) -> bool:
        """Cut a cable. Returns False when there was no such cable."""
        cable = connection if isinstance(connection, Cable) else Cable.from_record(connection)
        if cable not in self._cables:
            return False
        self._cut(cable, notify=True)
        return True

    def _cut(self, cable: Cable, *, notify: bool) -> None:
        self._cables.pop(cable, None)
        for table, key in ((self._incoming, cable.dst), (self._outgoing, cable.src)):
            items = table.get(key)
            if items and cable in items:
                items.remove(cable)
                if not items:
                    del table[key]
        if notify and cable.bus in (BUS_VALUE, BUS_PACKET):
            member = self._members.get(cable.dst_member)
            if member is not None:
                self._call(member, "on_value", cable.dst_pin, None)

    def replay_inputs(self, member_id: str) -> None:
        """Call ``on_value`` with the current value on each value input (a member rebuilt in place)."""
        member = self._member(member_id)
        for (mid, pin), cables in list(self._incoming.items()):
            if mid != member_id:
                continue
            for cable in cables:
                if cable.bus != BUS_VALUE:
                    continue
                value = self._values.get(cable.src)
                if value is not None:
                    self._call(member, "on_value", pin, _copy(value))

    # --- values -----------------------------------------------------------

    def outputs(self, member_id: str) -> dict[str, Any]:
        """Latest value or packet of each output of a member, by pin name (``outputs`` in the snapshot)."""
        return {pin: _copy(v) for (mid, pin), v in self._values.items() if mid == member_id}

    def _source_value(self, cable: Cable) -> Any:
        return self._values.get(cable.src)

    def _check_out(self, member_id: str, pin: str, bus: str) -> _Member:
        member = self._member(member_id)
        spec = member.pin(pin, "out")
        if member.pins is not None and spec is None:
            raise ValueError(f"{member.node_name or member_id} declares no out pin {pin!r}")
        if spec is not None and bus_class(spec.kind) != bus:
            raise ValueError(
                f"{member.node_name or member_id}.{pin} is a {spec.kind} pin, not a {bus} pin"
            )
        return member

    def _check_thread(self) -> None:
        scheduler = self.scheduler
        if scheduler is not None and not scheduler.on_loop_thread():
            raise RuntimeError("the cable bus is used only on the runner's loop thread")

    def _call(self, member: _Member, hook: str, *args: Any) -> None:
        sink = member.sink
        if sink is None:
            return
        fn = getattr(sink, hook, None)
        if not callable(fn):
            return
        try:
            fn(*args)
        except Exception as exc:  # noqa: BLE001 - one sink must not stop the others
            self.on_error(member.member_id, f"{hook}({args[0]!r})" if args else hook, exc)

    def write(self, member_id: str, pin: str, value: Any) -> None:
        self._check_thread()
        self._check_out(member_id, pin, BUS_VALUE)
        key = (member_id, pin)
        value = json_ready(value)
        if key in self._values and self._values[key] == value:
            return
        if value is None:
            self._values.pop(key, None)
        else:
            self._values[key] = value
        if self.on_output is not None:
            self.on_output(member_id, pin, _copy(value))
        for cable in list(self._outgoing.get(key, ())):
            if cable.bus != BUS_VALUE:
                continue
            sink = self._members.get(cable.dst_member)
            if sink is not None:
                self._call(sink, "on_value", cable.dst_pin, _copy(value))

    def emit(self, member_id: str, pin: str) -> None:
        self._check_thread()
        self._check_out(member_id, pin, BUS_WHEN)
        key = (member_id, pin)
        if key in self._emitting:
            return
        self._emitting.add(key)
        try:
            if self.on_when is not None:
                self.on_when(member_id, pin)
            for cable in list(self._outgoing.get(key, ())):
                if cable.bus != BUS_WHEN:
                    continue
                sink = self._members.get(cable.dst_member)
                if sink is not None:
                    self._call(sink, "on_when", cable.dst_pin)
        finally:
            self._emitting.discard(key)

    def deliver(self, member_id: str, pin: str, packet: Mapping[str, Any]) -> None:
        self._check_thread()
        self._check_out(member_id, pin, BUS_PACKET)
        if not isinstance(packet, Mapping):
            return
        delivery = str(packet.get("delivery") or "").strip()
        if not delivery:
            return
        key = (member_id, pin)
        if key in self._emitting:
            return
        body = packet.get("body")
        stored = json_ready(
            {
                "event": str(packet.get("event") or ""),
                "delivery": delivery,
                "body": body if isinstance(body, Mapping) else {},
            }
        )
        self._values[key] = stored
        self._emitting.add(key)
        try:
            if self.on_output is not None:
                self.on_output(member_id, pin, _copy(stored))
            for cable in list(self._outgoing.get(key, ())):
                if cable.bus != BUS_PACKET:
                    continue
                sink = self._members.get(cable.dst_member)
                if sink is not None:
                    self._call(sink, "on_value", cable.dst_pin, _copy(stored))
        finally:
            self._emitting.discard(key)

    def addressed_inputs(self, member_id: str, pin: str) -> list[dict[str, str]]:
        """``{"input_id", "graphtype"}`` for each sink cabled to an addressing output, in cable order."""
        out: list[dict[str, str]] = []
        for cable in self._outgoing.get((member_id, pin), ()):
            if cable.bus != BUS_ADDRESS:
                continue
            sink = self._members.get(cable.dst_member)
            out.append(
                {"input_id": cable.dst_member, "graphtype": sink.node_name if sink else ""}
            )
        return out

    def dispatch(
        self,
        member_id: str,
        pin: str,
        contract: Mapping[str, Any],
        only: Optional[Collection[str]] = None,
    ) -> list[str]:
        self._check_thread()
        self._check_out(member_id, pin, BUS_ADDRESS)
        inputs = self.addressed_inputs(member_id, pin)
        redis: Any = None
        if inputs:
            if self._redis is None:
                raise RuntimeError("this bus has no Redis; addressing cables cannot dispatch")
            redis = self._redis()
        # Raises WorkUnrouted with no input, WorkUndelivered when a sink has no listener.
        return dispatch_to_inputs(
            redis, inputs, contract, output_id=member_id, graph=self.graph, pin=pin, only=only
        )

    def forward(self, member_id: str, pin: str, fields: Mapping[str, Any]) -> list[str]:
        """Pass an order on to each sink of an addressing output, keeping its identity.

        ``wire.work.forward_to_inputs``: the first sink keeps the order id, a
        sink that is ``member_id`` itself is skipped. Same errors as :meth:`dispatch`.
        """
        self._check_thread()
        self._check_out(member_id, pin, BUS_ADDRESS)
        inputs = self.addressed_inputs(member_id, pin)
        redis: Any = None
        if any(target["input_id"] != member_id for target in inputs):
            if self._redis is None:
                raise RuntimeError("this bus has no Redis; addressing cables cannot dispatch")
            redis = self._redis()
        return forward_to_inputs(redis, inputs, fields, sender=member_id, pin=pin)

    def read(self, member_id: str, pin: str) -> Any:
        """Latest value (or packet) on a cabled input; ``None`` when unconnected.

        A name the member declares only as an output reads that output's own
        latest value.
        """
        member = self._member(member_id)
        key = (member_id, pin)
        cables = self._incoming.get(key)
        if cables:
            return _copy(self._values.get(cables[0].src))
        if member.pin(pin, "in") is None and member.pin(pin, "out") is not None:
            return _copy(self._values.get(key))
        return None

    def connected(self, member_id: str, pin: str) -> bool:
        """An input with a cable; for a name declared only as an output, an output with one."""
        member = self._member(member_id)
        key = (member_id, pin)
        if self._incoming.get(key):
            return True
        if member.pin(pin, "in") is None and member.pin(pin, "out") is not None:
            return bool(self._outgoing.get(key))
        return False

    def changed(self, member_id: str) -> None:
        if self.on_changed is not None:
            self.on_changed(member_id)


class MemberPort:
    """One member's :class:`samdesk_contracts.runner.model.ModelPort` on the headless bus.

    Timers and worker callbacks it arms are tied to it: :meth:`close` (member
    removed or rebuilt) cancels the timers and drops callbacks that arrive
    later, so a dropped model never runs again. A timer or callback that
    raises is reported through the bus's ``on_error`` for this member.
    """

    def __init__(self, bus: HeadlessBus, member_id: str) -> None:
        self.bus = bus
        self.member_id = member_id
        self._closed = False
        self._timers: set["Handle"] = set()

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True
        timers, self._timers = self._timers, set()
        for handle in timers:
            handle.cancel()

    def _open(self) -> None:
        if self._closed:
            raise RuntimeError(f"member {self.member_id}'s port is closed")

    def _guard(self, where: str, fn: Callable[..., Any], *args: Any) -> None:
        if self._closed:
            return
        try:
            fn(*args)
        except Exception as exc:  # noqa: BLE001
            self.bus.on_error(self.member_id, where, exc)

    # --- ModelPort --------------------------------------------------------

    def write(self, pin: str, value: Any) -> None:
        self._open()
        self.bus.write(self.member_id, pin, value)

    def emit(self, pin: str) -> None:
        self._open()
        self.bus.emit(self.member_id, pin)

    def deliver(self, pin: str, packet: Mapping[str, Any]) -> None:
        self._open()
        self.bus.deliver(self.member_id, pin, packet)

    def dispatch(
        self, pin: str, contract: Mapping[str, Any], only: Optional[Collection[str]] = None
    ) -> list[str]:
        self._open()
        return self.bus.dispatch(self.member_id, pin, contract, only)

    def forward(self, pin: str, fields: Mapping[str, Any]) -> list[str]:
        self._open()
        return self.bus.forward(self.member_id, pin, fields)

    def read(self, pin: str) -> Any:
        return self.bus.read(self.member_id, pin)

    def connected(self, pin: str) -> bool:
        return self.bus.connected(self.member_id, pin)

    def changed(self) -> None:
        if not self._closed:
            self.bus.changed(self.member_id)

    def _scheduler(self) -> "Scheduler":
        scheduler = self.bus.scheduler
        if scheduler is None:
            raise RuntimeError("this bus has no scheduler; timers and workers are unavailable")
        return scheduler

    def call_later(self, delay_sec: float, fn: Callable[[], None]) -> "Handle":
        self._open()
        holder: list["Handle"] = []

        def fire() -> None:
            if holder:
                self._timers.discard(holder[0])
            self._guard(f"timer {getattr(fn, '__name__', 'fn')}", fn)

        handle = self._scheduler().call_later(delay_sec, fire)
        holder.append(handle)
        self._timers.add(handle)
        return handle

    def submit(
        self,
        fn: Callable[[], Any],
        on_done: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[BaseException], None]] = None,
    ) -> None:
        self._open()
        name = getattr(fn, "__name__", "fn")

        def done(result: Any) -> None:
            if on_done is not None:
                self._guard(f"on_done of {name}", on_done, result)

        def failed(exc: BaseException) -> None:
            if on_error is not None:
                self._guard(f"on_error of {name}", on_error, exc)
            elif not self._closed:
                self.bus.on_error(self.member_id, f"worker {name}", exc)

        self._scheduler().submit(fn, done, failed)
