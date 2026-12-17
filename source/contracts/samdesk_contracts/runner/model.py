"""The node model contract: a node's state and logic with no display.

A graph runner builds one :class:`NodeModel` per graph member. The model owns
the member's state, reacts to its input pins, writes its output pins, runs its
timers, and serves its actions. A view (the Dear PyGui half, in the canvas)
renders the member's published snapshot and turns clicks into action
requests. ``source/contracts/redis/runner.md`` ("Node model") is the full
contract; this module is the abstract base and the checks the runner and the
tests share.

Threading: the runner calls every hook on its one event-loop thread. A hook
must not block; slow work (GitHub, git, Redis scans) goes through
``ctx.port.submit`` and comes back on the loop.

Pure: no Dear PyGui, no Redis client, no other samdesk package.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar, Collection, Mapping, Optional, Protocol

from samdesk_contracts.actions import ActionError, NodeAction, PinSpec, find_action
from samdesk_contracts.runner.kinds import (
    ADDRESSING_KINDS,
    BUS_ADDRESS,
    BUS_PACKET,
    BUS_VALUE,
    BUS_WHEN,
    CABLE_KINDS,
    bus_class,
)

MAX_TICK_HZ = 10.0
MODEL_SPEC_FUNCTION = "get_model_spec"


class Cancel(Protocol):
    def cancel(self) -> None: ...


class ModelPort(Protocol):
    """What the runner hands a model. Wave 1's headless bus implements it.

    Pins are named by the model's own pin name (``"when"``, ``"repo"``),
    never by a canvas tag.
    """

    def write(self, pin: str, value: Any) -> None:
        """Value output: store and, when changed, call ``on_value`` on each sink."""

    def emit(self, pin: str) -> None:
        """WHEN output: call ``on_when`` on each sink now."""

    def deliver(self, pin: str, packet: Mapping[str, Any]) -> None:
        """JSON output: store the packet and call ``on_value`` on each sink with a copy."""

    def dispatch(
        self, pin: str, contract: Mapping[str, Any], only: Optional[Collection[str]] = None
    ) -> list[str]:
        """Addressing output: one ``WORK`` hash per cabled sink; returns the order ids.

        ``only`` (sink member ids) limits the post to those sinks. A caller
        passes it only to retry the sinks a ``WorkUndelivered`` named in
        ``missed_inputs``; a port that lacks it is never called with it.

        Raises ``samdesk_contracts.wire.work.WorkUnrouted`` with no sink and
        ``WorkUndelivered`` when a sink has no listener, as the canvas does.
        """

    def forward(self, pin: str, fields: Mapping[str, Any]) -> list[str]:
        """Addressing output: pass an arrived order on to each cabled sink.

        The ``WORK`` hash keeps its identity
        (``samdesk_contracts.wire.work.forward_to_inputs``): the first sink
        gets the order's own ``order_id``, ``where`` / ``graphtype`` become the
        sink's node name, and a sink that is this member is skipped. Raises
        ``WorkUnrouted`` / ``WorkUndelivered`` as :meth:`dispatch` does.
        Task Stage and Switch use it; an order made here uses :meth:`dispatch`.
        """

    def read(self, pin: str) -> Any:
        """Latest value (or packet) on a cabled input; ``None`` when unconnected."""

    def connected(self, pin: str) -> bool: ...

    def changed(self) -> None:
        """``state()`` changed. The runner republishes it, at most ten times a second."""

    def call_later(self, delay_sec: float, fn: Callable[[], None]) -> Cancel:
        """Run ``fn`` on the loop after ``delay_sec``."""

    def submit(
        self,
        fn: Callable[[], Any],
        on_done: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[BaseException], None]] = None,
    ) -> None:
        """Run ``fn`` on a worker; ``on_done`` / ``on_error`` run back on the loop."""


@dataclass(frozen=True)
class ModelContext:
    """Who the model is and how it reaches the bus."""

    graph: str
    member_id: str
    port: ModelPort
    parameters: Mapping[str, str] = field(default_factory=dict)
    redis_url: str = ""


class NodeModel:
    """Abstract base for a node's model. Subclass it beside the node's entry module.

    Declarations (class attributes):

    - ``node_name``: the catalog name (``"Pulse"``).
    - ``pins``: :class:`PinSpec` tuple, the same pins the view draws.
    - ``parameter_names``: from ``parameters.yaml`` (``load_parameter_names``).
    - ``backends`` / ``backend_parameter_names``: endpoints the runner asks the
      Supervisor to keep running for this member, and the parameters they get.
    - ``actions``: the public calls, the node's existing ``ACTIONS`` tuple
      (``API.md``, parity test). ``inputs``: private view inputs (slider moved,
      text typed) that are not public API and are never offered to MCP.
      Either kind is served by the method named by the last dotted part of
      ``NodeAction.fn`` (``"task_stage_app.stamp"`` → ``self.stamp(**args)``).
    - ``address_sink``: the runner subscribes ``WORK:<member_id>`` and calls
      ``on_address``. Leave it ``False`` when a back-end serves that channel.
    - ``tick_hz``: ``0`` for no tick, else at most :data:`MAX_TICK_HZ`.

    Required: :meth:`state` and :meth:`restore`. Every other hook is optional.
    """

    node_name: ClassVar[str] = ""
    pins: ClassVar[tuple[PinSpec, ...]] = ()
    parameter_names: ClassVar[tuple[str, ...]] = ()
    backends: ClassVar[tuple[str, ...]] = ()
    backend_parameter_names: ClassVar[tuple[str, ...]] = ()
    actions: ClassVar[tuple[NodeAction, ...]] = ()
    inputs: ClassVar[tuple[NodeAction, ...]] = ()
    address_sink: ClassVar[bool] = False
    tick_hz: ClassVar[float] = 0.0

    def __init__(self, ctx: ModelContext) -> None:
        self.ctx = ctx
        self._parameters: dict[str, str] = {
            name: str(ctx.parameters.get(name, "")) for name in self.parameter_names
        }

    # --- required ---------------------------------------------------------

    def state(self) -> dict[str, Any]:
        """JSON-ready snapshot of everything a view shows and a reload must keep."""
        raise NotImplementedError

    def restore(self, state: Mapping[str, Any]) -> None:
        """Take back a snapshot from :meth:`state`, possibly from an older version: ignore unknown keys, default missing ones."""
        raise NotImplementedError

    # --- optional hooks ---------------------------------------------------

    def start(self) -> None:
        """Called once after ``restore`` (or with no restore) and after cables are seated."""

    def stop(self) -> None:
        """Called before the member is removed, the runner reloads, or the runner exits."""

    def on_value(self, pin: str, value: Any) -> None:
        """A value or packet input changed. ``None`` means the cable was cut."""

    def on_when(self, pin: str) -> None:
        """A WHEN input fired."""

    def on_address(self, pin: str, fields: Mapping[str, str]) -> None:
        """A ``WORK`` hash arrived for this member (only with ``address_sink``)."""

    def tick(self, dt: float) -> None:
        """Called ``tick_hz`` times a second with the real elapsed seconds."""

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        """Graph parameters changed by a design command or a view input."""

    def pin_live(self, pin: str, role: str) -> bool:
        """Whether ``pin`` takes a cable now. A parked multiplexer position does not.

        The default is the declared ``PinSpec.live``; a model with a cable
        multiplexer (Issue Selector) answers from its live position. Unknown
        pins are not live.
        """
        for spec in self.pins:
            if spec.name == pin and spec.role == role:
                return bool(spec.live)
        return False

    # --- parameters -------------------------------------------------------

    def parameters(self) -> dict[str, str]:
        """Live graph parameters. ``save`` writes these to the graph file."""
        return dict(self._parameters)

    def set_parameters(self, values: Mapping[str, Any]) -> dict[str, str]:
        """Set declared parameters; returns what changed and calls :meth:`on_parameters`."""
        unknown = sorted(set(values) - set(self.parameter_names))
        if unknown:
            raise ValueError(f"{self.node_name} has no parameter {', '.join(unknown)}")
        changed = {
            name: str(value)
            for name, value in values.items()
            if self._parameters.get(name) != str(value)
        }
        if changed:
            self._parameters.update(changed)
            self.on_parameters(changed)
            self.changed()
        return changed

    def backend_parameters(self) -> dict[str, str]:
        """The launch parameters for ``backend_ensure`` (``MEMBER_ID`` is added there)."""
        return {name: self._parameters.get(name, "") for name in self.backend_parameter_names}

    # --- emit helpers -----------------------------------------------------

    def _pin(self, name: str, role: str, bus: str) -> None:
        for pin in self.pins:
            if pin.name == name and pin.role == role:
                if bus_class(pin.kind) != bus:
                    raise ValueError(
                        f"{self.node_name}.{name} is a {pin.kind} pin, not a {bus} pin"
                    )
                return
        raise ValueError(f"{self.node_name} declares no {role} pin {name!r}")

    def emit_value(self, pin: str, value: Any) -> None:
        self._pin(pin, "out", BUS_VALUE)
        self.ctx.port.write(pin, value)

    def emit_when(self, pin: str = "when") -> None:
        self._pin(pin, "out", BUS_WHEN)
        self.ctx.port.emit(pin)

    def emit_json(self, pin: str, packet: Mapping[str, Any]) -> None:
        self._pin(pin, "out", BUS_PACKET)
        self.ctx.port.deliver(pin, packet)

    def emit_work(
        self, pin: str, contract: Mapping[str, Any], only: Optional[Collection[str]] = None
    ) -> list[str]:
        self._pin(pin, "out", BUS_ADDRESS)
        if only is None:
            return self.ctx.port.dispatch(pin, contract)
        return self.ctx.port.dispatch(pin, contract, only=only)

    def forward_work(self, pin: str, fields: Mapping[str, Any]) -> list[str]:
        """Pass an order that arrived in :meth:`on_address` on, keeping its identity."""
        self._pin(pin, "out", BUS_ADDRESS)
        return self.ctx.port.forward(pin, fields)

    def read(self, pin: str) -> Any:
        return self.ctx.port.read(pin)

    def connected(self, pin: str) -> bool:
        return self.ctx.port.connected(pin)

    def changed(self) -> None:
        self.ctx.port.changed()

    # --- actions ----------------------------------------------------------

    @classmethod
    def find(cls, name: str) -> Optional[NodeAction]:
        """A public action, else a view input, by name (case ignored)."""
        return find_action(cls.actions, name) or find_action(cls.inputs, name)

    def call(self, name: str, args: Optional[Mapping[str, Any]] = None) -> Any:
        """Validate ``args`` and run the action or input. Raises :class:`ActionError`."""
        action = self.find(name)
        if action is None:
            known = ", ".join(a.name for a in (*self.actions, *self.inputs)) or "none"
            raise ActionError(f"{self.node_name} has no action {name!r}. Actions: {known}.")
        kwargs = action.check_args(args)
        method = getattr(self, method_name(action), None)
        if not callable(method):
            raise ActionError(f"{self.node_name} does not implement {action.name}")
        return method(**kwargs)


def method_name(action: NodeAction) -> str:
    """The model method that serves ``action``: the last part of a dotted ``fn``."""
    fn = action.fn
    if callable(fn):
        return getattr(fn, "__name__", "")
    return str(fn).rsplit(".", 1)[-1]


@dataclass(frozen=True)
class ModelSpec:
    """What a node's entry module returns from ``get_model_spec()``, beside ``get_fe_spec``."""

    name: str
    model: type[NodeModel]


def check_model_class(cls: type[NodeModel]) -> list[str]:
    """Problems with a model's declarations; empty when it fits the contract."""
    problems: list[str] = []
    label = cls.__name__
    if not isinstance(cls, type) or not issubclass(cls, NodeModel):
        return [f"{label} is not a NodeModel"]
    if not cls.node_name:
        problems.append(f"{label}: node_name is empty")
    if cls.state is NodeModel.state or cls.restore is NodeModel.restore:
        problems.append(f"{label}: state() and restore() are required")
    seen: set[tuple[str, str]] = set()
    address_inputs = 0
    for pin in cls.pins:
        if pin.kind not in CABLE_KINDS:
            problems.append(f"{label}: pin {pin.name} has unknown kind {pin.kind!r}")
            continue
        if (pin.name, pin.role) in seen:
            problems.append(f"{label}: two {pin.role} pins named {pin.name!r}")
        seen.add((pin.name, pin.role))
        if pin.role == "in" and pin.kind in ADDRESSING_KINDS:
            address_inputs += 1
    if address_inputs > 1:
        problems.append(f"{label}: at most one addressing input (WORK:<member_id> is one channel)")
    if cls.address_sink and address_inputs != 1:
        problems.append(f"{label}: address_sink needs exactly one addressing input pin")
    if cls.address_sink and cls.backends:
        problems.append(f"{label}: address_sink and a back-end would both listen on WORK:<member_id>")
    if not 0.0 <= float(cls.tick_hz) <= MAX_TICK_HZ:
        problems.append(f"{label}: tick_hz must be 0..{MAX_TICK_HZ:g}")
    extra = sorted(set(cls.backend_parameter_names) - set(cls.parameter_names))
    if extra:
        problems.append(f"{label}: backend parameters {', '.join(extra)} are not parameters")
    names: set[str] = set()
    for action in (*cls.actions, *cls.inputs):
        key = action.name.casefold()
        if key in names:
            problems.append(f"{label}: action {action.name} is declared twice")
        names.add(key)
        if not callable(getattr(cls, method_name(action), None)):
            problems.append(f"{label}: no method {method_name(action)!r} for {action.name}")
    return problems

