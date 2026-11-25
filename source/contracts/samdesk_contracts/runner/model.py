"""Headless node model. Pure: no Dear PyGui, no Redis client.

A graph runner holds one :class:`NodeModel` per member. The model is the
node's state and logic. A view never calls it. The view reads
:func:`view_state`, which is the JSON object stored on
``RUNNER:MEMBER:<graph>:<member>``, and sends clicks as action commands.

Declarations live on the class, the same facts ``FeSpec`` carries for a
front-end:

- ``node_name`` — catalog id (``Pulse``, ``CursorCloudFactory``).
- ``pins`` — ``PinSpec`` rows. Kinds are live kinds from
  :data:`samdesk_contracts.runner.cables.PIN_KINDS`.
- ``parameters`` — env-var-shaped names, the ``parameters.yaml`` list.
- ``backends`` — Supervisor endpoint names this member asks to be launched.
  Empty for a node with no back-end.
- ``actions`` — ``NodeAction`` rows. ``perform`` validates arguments with
  those rows and calls ``fn(model, **kwargs)``. The first argument is the
  model, not a Dear PyGui tag. Canvas actions keep today's ``tag_prefix``
  calling convention until a node is split; the two hosts do not share a
  function.
- ``summary`` — one sentence.
- ``wants_tick`` — when true, the runner calls :meth:`tick` at about 10 Hz.
  ``dt`` is seconds since the previous tick, not a frame delta. The default
  is false, and a model that leaves it false is not ticked.
- ``factory`` — true when the back-end writes ``CLOUDRUN`` or ``REMOTERUN``.
  The runner copies this onto ``BackendCommand.factory``. It does not change
  those hashes.

``get_model_spec()`` in the node's entry module returns
:func:`spec_from_model` of the class. Discovery of that function is the
runner's job, not this module's.

Cables arrive as:

- :meth:`on_value` — a value kind's latest value, already checked by
  :func:`samdesk_contracts.runner.cables.validate_pin_value`.
- :meth:`on_when` — a ``when`` pulse. No payload.
- :meth:`on_address` — the string fields of a ``WORK`` hash delivered on
  this member's existing ``WORK:<member id>`` channel. The runner subscribes.
  A back-end that still subscribes itself must not also be subscribed here.

The model sends on its own output pins:

- :meth:`emit_value` — value kinds, including ``json`` packets and folder
  grant names.
- :meth:`emit_when` — a pulse.
- :meth:`emit_address` — an addressing pin. The mapping is stringified with
  ``stringify_work`` and handed to the bus, which posts it with
  ``dispatch_work``. This module does not open Redis.

:meth:`state` returns a JSON object: the face, small enough to publish, with
no secrets and no host paths. :meth:`restore` loads that object back. The
graph file does not store it. Graph parameters are
:meth:`parameter_values`, which come from the member record, not from
``state``.

A view binds by treating that object as its only input. In-process code
passes the model to :func:`view_state`. The canvas passes the member hash
or a :class:`~samdesk_contracts.runner.protocol.MemberSnapshot`. Both return
the same kind of dict. The view does not import the model class to render,
and it does not write the model. A click is an action command. A design
edit is a design command.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Mapping

from samdesk_contracts.actions import ActionError, NodeAction, PinSpec, find_action
from samdesk_contracts.parameters import normalize_parameters
from samdesk_contracts.runner.cables import (
    ADDRESSING_KINDS,
    PIN_KINDS,
    PULSE_KINDS,
    VALUE_KINDS,
    canonical_kind,
    validate_pin_value,
)
from samdesk_contracts.runner.errors import ProtocolError
from samdesk_contracts.runner.protocol import (
    MemberSnapshot,
    _endpoint,
    _json_copy,
    require_member,
)
from samdesk_contracts.secrets import is_secret_name
from samdesk_contracts.wire.work import stringify_work


class ModelBus:
    """What a runner gives a model so ``emit_*`` can leave the process.

    Wave 1 supplies the in-process bus. The methods take the member id the
    model was built with, the output pin name, and a value the contract has
    already checked.
    """

    def emit_value(self, member_id: str, pin: str, value: Any) -> None:
        raise ProtocolError("emit_value is not bound")

    def emit_when(self, member_id: str, pin: str) -> None:
        raise ProtocolError("emit_when is not bound")

    def emit_address(self, member_id: str, pin: str, fields: Mapping[str, str]) -> None:
        raise ProtocolError("emit_address is not bound")


@dataclass(frozen=True)
class ModelSpec:
    """The part of a node the runner can read without constructing the model."""

    name: str
    summary: str
    model: type["NodeModel"]
    pins: tuple[PinSpec, ...] = ()
    parameters: tuple[str, ...] = ()
    backends: tuple[str, ...] = ()
    actions: tuple[NodeAction, ...] = ()
    wants_tick: bool = False
    factory: bool = False


class NodeModel(ABC):
    """State and logic for one graph member. Subclasses override the hooks they use."""

    node_name: str = ""
    pins: tuple[PinSpec, ...] = ()
    parameters: tuple[str, ...] = ()
    backends: tuple[str, ...] = ()
    actions: tuple[NodeAction, ...] = ()
    summary: str = ""
    wants_tick: bool = False
    factory: bool = False

    def __init__(self, member_id: str, parameters: Mapping[str, Any] | None = None) -> None:
        self.member_id = require_member(member_id)
        self._parameter_values = normalize_parameters(parameters, type(self).parameters)
        self._bus: ModelBus | None = None

    @abstractmethod
    def state(self) -> dict[str, Any]:
        """JSON object the view renders. Not the graph file."""

    @abstractmethod
    def restore(self, state: Mapping[str, Any]) -> None:
        """Replace runtime state from a snapshot. Unknown keys are the subclass's choice."""

    def on_value(self, pin: str, value: Any) -> None:
        """A cabled value input received ``value``. ``pin`` is this model's input name."""
        return None

    def on_when(self, pin: str) -> None:
        """A cabled ``when`` input pulsed. There is no stored value."""
        return None

    def on_address(self, pin: str, fields: Mapping[str, str]) -> None:
        """A ``WORK`` hash arrived on this member for addressing input ``pin``."""
        return None

    def tick(self, dt: float) -> None:
        """Advance a model that opted in with ``wants_tick``. ``dt`` is seconds."""
        return None

    def bind_bus(self, bus: ModelBus) -> None:
        """Attach the runner's bus. ``emit_*`` fails until this is called."""
        self._bus = bus

    def parameter_values(self) -> dict[str, str]:
        """Graph parameters for this member, restricted to the declared names."""
        return dict(self._parameter_values)

    def replace_parameters(self, parameters: Mapping[str, Any] | None) -> None:
        """Install a new parameter object from a ``set_parameters`` command."""
        self._parameter_values = normalize_parameters(parameters, type(self).parameters)

    def emit_value(self, pin: str, value: Any) -> None:
        """Publish a value-kind output. The bus keeps the latest value."""
        spec = self._output(pin)
        if spec.kind not in VALUE_KINDS:
            raise ProtocolError(f"{pin} is {spec.kind}, not a value pin")
        self._require_bus().emit_value(self.member_id, pin, validate_pin_value(spec.kind, value))

    def emit_when(self, pin: str) -> None:
        """Pulse a ``when`` output."""
        spec = self._output(pin)
        if spec.kind not in PULSE_KINDS:
            raise ProtocolError(f"{pin} is {spec.kind}, not a when pin")
        self._require_bus().emit_when(self.member_id, pin)

    def emit_address(self, pin: str, fields: Mapping[str, Any]) -> None:
        """Hand an addressing output to the bus as ``WORK`` string fields.

        The bus posts those fields with ``dispatch_work`` to each cabled
        input member. Required cloud-order keys are checked there, not here,
        because a stage may forward a partial package.
        """
        spec = self._output(pin)
        if spec.kind not in ADDRESSING_KINDS:
            raise ProtocolError(f"{pin} is {spec.kind}, not an addressing pin")
        if not isinstance(fields, Mapping):
            raise ProtocolError("emit_address takes a field mapping")
        self._require_bus().emit_address(self.member_id, pin, stringify_work(fields))

    def perform(self, name: str, args: Mapping[str, Any] | None = None) -> Any:
        """Run a declared action. ``ActionError`` names the arguments that were wrong."""
        action = find_action(type(self).actions, name)
        if action is None:
            raise ActionError(
                f"unknown action {name!r} on {type(self).node_name or type(self).__name__}"
            )
        kwargs = action.check_args(args)
        return action.resolve()(self, **kwargs)

    def _output(self, name: str) -> PinSpec:
        for pin in type(self).pins:
            if pin.name == name and pin.role == "out":
                return pin
        raise ProtocolError(f"{type(self).__name__} has no output {name!r}")

    def _require_bus(self) -> ModelBus:
        if self._bus is None:
            raise ProtocolError("no bus bound")
        return self._bus


def spec_from_model(model: type[NodeModel]) -> ModelSpec:
    """Read a model class into a :class:`ModelSpec`. Raises when the declaration is wrong."""
    if not isinstance(model, type) or not issubclass(model, NodeModel) or model is NodeModel:
        raise ProtocolError("spec_from_model expects a NodeModel subclass")
    name = str(model.node_name or "").strip()
    try:
        name = _endpoint(name)
    except ProtocolError as exc:
        raise ProtocolError(f"{model.__name__} node_name {model.node_name!r} is not a catalog id") from exc
    pins: list[PinSpec] = []
    seen: set[tuple[str, str]] = set()
    for pin in tuple(model.pins):
        if not isinstance(pin, PinSpec):
            raise ProtocolError(f"{name} pin {pin!r} is not a PinSpec")
        live = canonical_kind(pin.kind)
        if live != pin.kind or live not in PIN_KINDS:
            raise ProtocolError(f"{name} pin {pin.name} must declare a live kind, not {pin.kind!r}")
        key = (pin.name, pin.role)
        if key in seen:
            raise ProtocolError(f"{name} declares {pin.name} {pin.role} twice")
        seen.add(key)
        pins.append(pin)
    parameters = tuple(model.parameters)
    if len(parameters) != len(set(parameters)):
        raise ProtocolError(f"{name} repeats a parameter name")
    for param in parameters:
        if not is_secret_name(param):
            raise ProtocolError(f"{name} parameter {param!r} is not an env-var-shaped name")
    backends: list[str] = []
    for backend in tuple(model.backends):
        backends.append(_endpoint(backend))
    actions: list[NodeAction] = []
    for action in tuple(model.actions):
        if not isinstance(action, NodeAction):
            raise ProtocolError(f"{name} action {action!r} is not a NodeAction")
        actions.append(action)
    if not isinstance(model.wants_tick, bool) or not isinstance(model.factory, bool):
        raise ProtocolError(f"{name} wants_tick and factory must be bools")
    return ModelSpec(
        name=name,
        summary=str(model.summary or ""),
        model=model,
        pins=tuple(pins),
        parameters=parameters,
        backends=tuple(backends),
        actions=tuple(actions),
        wants_tick=model.wants_tick,
        factory=model.factory,
    )


def publishable_state(model: NodeModel) -> dict[str, Any]:
    """``state()`` as a JSON object. Tuples become lists. NaN is rejected."""
    raw = model.state()
    if not isinstance(raw, dict):
        raise ProtocolError("state() must return a dict")
    copied = _json_copy(raw, "state()")
    if not isinstance(copied, dict):
        raise ProtocolError("state() must return a JSON object")
    return copied


def view_state(source: NodeModel | MemberSnapshot | Mapping[str, Any]) -> dict[str, Any]:
    """The dict a view renders, copied so the view cannot change the model or the hash."""
    if isinstance(source, NodeModel):
        state: Mapping[str, Any] = publishable_state(source)
    elif isinstance(source, MemberSnapshot):
        state = source.state
    elif isinstance(source, Mapping) and "v" in source and "state" in source:
        state = MemberSnapshot.parse(source).state
    else:
        raise ProtocolError("a view binds to a NodeModel or a member snapshot")
    copied = _json_copy(dict(state), "view state")
    if not isinstance(copied, dict):
        raise ProtocolError("view state must be a JSON object")
    return copied
