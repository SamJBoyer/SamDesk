"""The node model a graph runner hosts, and how a view binds to it.

This is the contract. Wave 1 builds the bus that calls it. Wave 2 loads a
graph and asks each node for a :class:`ModelSpec`. No node is migrated here,
and nothing here imports Dear PyGui.

A model is the headless half of a node. It declares its pins, its parameter
names, the back-ends it needs, and its actions. It answers when a cable
fires, and it emits on its own outputs through a bus the runner binds. It
does not draw, and it does not spawn a process.

A view never holds the model. It draws the member snapshot the runner
publishes (``model``, ``outputs``, ``when``) and the member's ``parameters``.
A click becomes an :class:`~samdesk_contracts.runner.messages.ActionRequest`.
A drag, a cable, or a parameter edit becomes a
:class:`~samdesk_contracts.runner.messages.DesignCommand`. The view does not
call ``on_value`` or ``emit_value``.

Declaration. A node that can run headless exports ``get_model_spec`` beside
``get_fe_spec``::

    def get_model_spec(parameters: Mapping[str, str] | None = None) -> ModelSpec: ...

This package does not discover that function. The spec's ``model`` callable
is ``(member_id, parameters) -> NodeModel``. ``pins``, ``parameter_names``,
``backends``, and ``actions`` are the same facts the front-end spec already
carries, so a runner can wire the member before it constructs the model.
``wants_tick`` asks the runner for ``tick(dt)`` at about ``TICK_HZ``. Models
that leave it false are not ticked. There is no frame tick.

Pins use the live kinds in :data:`~samdesk_contracts.runner.kinds.PIN_KINDS`.
A legacy spelling is not a declaration. Parameters are env-shaped names, the
same shape as ``parameters.yaml``. ``backends`` names Supervisor
``node_endpoint`` values. The runner requests those processes; it does not
start them. Actions are :class:`~samdesk_contracts.actions.NodeAction` values,
and a call still enters the function as ``fn(tag_prefix, **args)`` with
``tag_prefix`` equal to ``samdesk::{member_id}``.

State. ``state`` returns a JSON object the runner stores under the envelope
key ``model``. ``restore`` receives that object and nothing else. Outputs and
WHEN times live beside it, owned by the runner. The default ``restore``
accepts any object and keeps it nowhere, so a model with no memory can ignore
it. A model that has memory overrides both.

Cables, inside one runner:

- ``value`` (signal, color, gate, model, repo, target, command, folder) calls
  ``on_value(pin, value)`` with the latest value. The model emits with
  ``emit_value``. A gate is a number, not a WHEN.
- ``when`` calls ``on_when(pin)`` and emits with ``emit_when``.
- ``address`` (work, why, work_order, task) calls ``on_address(pin, fields)``
  with a flat WORK-shaped map. ``emit_address`` hands that map to the bus,
  which still delivers it with ``dispatch_work``. The ``WORK:`` hash and the
  ``WORK:`` pub/sub do not change.
- ``json`` calls ``on_json(pin, packet)`` with ``event``, ``delivery``, and
  ``body``. ``emit_json`` checks that shape.

Emitting checks the pin is an output of that bus class, checks the value, and
requires a bound bus. A model that emits before ``bind_bus`` fails rather
than dropping the value.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol

from samdesk_contracts.actions import ActionError, NodeAction, PinSpec, find_action
from samdesk_contracts.parameters import normalize_parameters
from samdesk_contracts.runner.kinds import (
    ADDRESSING_KINDS,
    BUS_ADDRESS,
    BUS_JSON,
    BUS_VALUE,
    BUS_WHEN,
    PIN_KINDS,
    address_payload,
    bus_class,
    check_bus_value,
)
from samdesk_contracts.runner.protocol import (
    ERR_ACTION_FAILED,
    ERR_ACTION_RESULT,
    ERR_BAD_ARGS,
    ERR_KIND_MISMATCH,
    ERR_UNKNOWN_ACTION,
    ERR_UNKNOWN_PIN,
    RunnerProtocolError,
    json_ready,
    member_id_text,
    node_name_text,
    pin_name,
    strict_parameters,
    tag_prefix,
)


class ModelBus(Protocol):
    """What a runner gives a model so ``emit_*`` can reach other members.

    The bus is in-process. These methods are not Redis commands.
    """

    def deliver_value(self, member_id: str, pin: str, value: Any) -> None:
        """Latest value on one output."""

    def deliver_when(self, member_id: str, pin: str) -> None:
        """One WHEN pulse."""

    def deliver_address(self, member_id: str, pin: str, fields: Mapping[str, Any]) -> None:
        """One WORK-shaped map on an addressing output."""

    def deliver_json(self, member_id: str, pin: str, packet: Mapping[str, Any]) -> None:
        """One JSON packet on a json output."""


class NodeModel:
    """Base for a headless node. Handlers and ``tick`` default to doing nothing.

    Concrete on purpose: a model that only emits, or only answers an action,
    should not have to stub the other methods. Subclasses call
    ``super().__init__(member_id, parameters)``.
    """

    node_name: str = ""
    pins: tuple[PinSpec, ...] = ()
    parameter_names: tuple[str, ...] = ()
    backends: tuple[str, ...] = ()
    actions: tuple[NodeAction, ...] = ()
    wants_tick: bool = False

    def __init__(self, member_id: str, parameters: Mapping[str, str] | None = None) -> None:
        self.member_id = member_id_text(member_id)
        self._bus: ModelBus | None = None
        self.parameters: dict[str, str] = {}
        self.apply_parameters(parameters)

    def bind_bus(self, bus: ModelBus) -> None:
        """Attach the runner's bus. Replaces any bus already bound."""
        self._bus = bus

    def state(self) -> dict[str, Any]:
        """JSON object to restore later. The default remembers nothing."""
        return {}

    def restore(self, state: Mapping[str, Any]) -> None:
        """Take back the object :meth:`state` returned. The default discards it."""
        if not isinstance(state, Mapping):
            raise RunnerProtocolError("restore state is not an object")

    def on_value(self, pin: str, value: Any) -> None:
        """A value cable delivered ``value`` to input ``pin``."""

    def on_when(self, pin: str) -> None:
        """A WHEN cable fired input ``pin``."""

    def on_address(self, pin: str, fields: Mapping[str, Any]) -> None:
        """An addressing cable delivered a WORK-shaped map to input ``pin``."""

    def on_json(self, pin: str, packet: Mapping[str, Any]) -> None:
        """A JSON cable delivered one packet to input ``pin``."""

    def tick(self, dt: float) -> None:
        """Optional. ``dt`` is seconds since the previous tick. Not a frame."""

    def apply_parameters(self, values: Mapping[str, str] | None) -> dict[str, str]:
        """Replace stored parameters with the declared names only.

        A model that declares no names stores ``{}``. Names the declaration
        does not list are dropped, which is what a hand-edited graph already
        gets from ``normalize_parameters``.
        """
        if self.parameter_names:
            stored = normalize_parameters(values, self.parameter_names)
        else:
            stored = {}
        self.parameters = dict(stored)
        return dict(stored)

    def read_parameters(self) -> dict[str, str]:
        """The parameters a ``save`` writes back. A copy."""
        return dict(self.parameters)

    def emit_value(self, pin: str, value: Any) -> Any:
        """Emit a checked value on an output of a value kind. Returns the checked value."""
        spec = self._output(pin, BUS_VALUE)
        checked = check_bus_value(spec.kind, value)
        self._bus_or_fail().deliver_value(self.member_id, spec.name, checked)
        return checked

    def emit_when(self, pin: str) -> None:
        """Fire an output whose kind is ``when``."""
        spec = self._output(pin, BUS_WHEN)
        self._bus_or_fail().deliver_when(self.member_id, spec.name)

    def emit_address(self, pin: str, fields: Mapping[str, Any]) -> dict[str, Any]:
        """Emit a WORK-shaped map on an addressing output."""
        spec = self._output(pin, BUS_ADDRESS)
        if spec.kind not in ADDRESSING_KINDS:
            raise RunnerProtocolError(
                f"{spec.name} is not an addressing pin",
                code=ERR_KIND_MISMATCH,
            )
        payload = address_payload(fields)
        self._bus_or_fail().deliver_address(self.member_id, spec.name, payload)
        return payload

    def emit_json(self, pin: str, packet: Mapping[str, Any]) -> dict[str, Any]:
        """Emit one JSON packet on a json output."""
        spec = self._output(pin, BUS_JSON)
        checked = check_bus_value(spec.kind, packet)
        if not isinstance(checked, dict):
            raise RunnerProtocolError("json packet is not an object")
        self._bus_or_fail().deliver_json(self.member_id, spec.name, checked)
        return checked

    def invoke(self, action: str, args: Mapping[str, Any] | None = None) -> Any:
        """Run one declared action. The return value is the function's own.

        Unknown names are ``unknown_action``. Arguments that fail
        :meth:`NodeAction.check_args` are ``bad_args``. Any other exception
        from the function is ``action_failed``. A return that is not JSON is
        the runner's problem: it reports ``action_result`` via
        :func:`action_result` and does not publish the value.
        """
        found = find_action(self.actions, action)
        if found is None:
            raise RunnerProtocolError(
                f"unknown action {action!r}",
                code=ERR_UNKNOWN_ACTION,
            )
        try:
            kwargs = found.check_args(args)
            fn = found.resolve()
        except ActionError as exc:
            raise RunnerProtocolError(str(exc), code=ERR_BAD_ARGS) from exc
        try:
            return fn(tag_prefix(self.member_id), **kwargs)
        except ActionError as exc:
            raise RunnerProtocolError(str(exc), code=ERR_BAD_ARGS) from exc
        except RunnerProtocolError:
            raise
        except Exception as exc:
            raise RunnerProtocolError(fault_text(exc), code=ERR_ACTION_FAILED) from exc

    def _output(self, pin: str, family: str) -> PinSpec:
        name = pin_name(pin)
        for spec in self.pins:
            if spec.name == name and spec.role == "out":
                if bus_class(spec.kind) != family:
                    raise RunnerProtocolError(
                        f"{name} is {bus_class(spec.kind)}, not {family}",
                        code=ERR_KIND_MISMATCH,
                    )
                return spec
        raise RunnerProtocolError(f"pin {name!r} is not an output", code=ERR_UNKNOWN_PIN)

    def _bus_or_fail(self) -> ModelBus:
        if self._bus is None:
            raise RunnerProtocolError("model has no bus")
        return self._bus


def action_result(value: Any) -> Any:
    """The JSON a successful action reply may carry. Anything else is ``action_result``."""
    try:
        return json_ready(value)
    except RunnerProtocolError as exc:
        raise RunnerProtocolError(str(exc), code=ERR_ACTION_RESULT) from exc


def fault_text(exc: BaseException) -> str:
    text = " ".join(str(exc).split())
    return text or exc.__class__.__name__


@dataclass(frozen=True)
class ModelSpec:
    """How a runner constructs one node without importing its front end.

    ``model(member_id, parameters)`` returns the :class:`NodeModel`. The other
    fields are the declaration, checked here so a bad spec fails at import
    rather than when a cable fires.
    """

    name: str
    model: Callable[[str, Mapping[str, str] | None], NodeModel]
    pins: tuple[PinSpec, ...] = ()
    parameter_names: tuple[str, ...] = ()
    backends: tuple[str, ...] = ()
    actions: tuple[NodeAction, ...] = ()
    summary: str = ""
    wants_tick: bool = False
    default_width: int = 160
    default_height: int = 120

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", node_name_text(self.name))
        if not callable(self.model):
            raise RunnerProtocolError(f"{self.name} model is not callable")
        pins = tuple(self.pins)
        seen: set[tuple[str, str]] = set()
        for spec in pins:
            if not isinstance(spec, PinSpec):
                raise RunnerProtocolError(f"{self.name} pin is not a PinSpec")
            if spec.kind not in PIN_KINDS:
                raise RunnerProtocolError(
                    f"{self.name} pin {spec.name} kind {spec.kind!r} is not a live kind"
                )
            pin_name(spec.name)
            key = (spec.name, spec.role)
            if key in seen:
                raise RunnerProtocolError(f"{self.name} declares {spec.name} {spec.role} twice")
            seen.add(key)
        names = tuple(self.parameter_names)
        strict_parameters({name: "" for name in names})
        if len(set(names)) != len(names):
            raise RunnerProtocolError(f"{self.name} repeats a parameter name")
        backends = tuple(node_name_text(item) for item in self.backends)
        actions = tuple(self.actions)
        folded: set[str] = set()
        for action in actions:
            if not isinstance(action, NodeAction):
                raise RunnerProtocolError(f"{self.name} action is not a NodeAction")
            token = action.name.casefold()
            if token in folded:
                raise RunnerProtocolError(f"{self.name} declares action {action.name} twice")
            folded.add(token)
        if not isinstance(self.wants_tick, bool):
            raise RunnerProtocolError(f"{self.name} wants_tick must be true or false")
        _size("default_width", self.default_width)
        _size("default_height", self.default_height)
        if not isinstance(self.summary, str):
            raise RunnerProtocolError(f"{self.name} summary is not a string")
        object.__setattr__(self, "pins", pins)
        object.__setattr__(self, "parameter_names", names)
        object.__setattr__(self, "backends", backends)
        object.__setattr__(self, "actions", actions)


def _size(what: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise RunnerProtocolError(f"{what} must be a positive integer")


__all__ = [
    "ModelBus",
    "ModelSpec",
    "NodeModel",
    "action_result",
]
