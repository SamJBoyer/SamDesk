"""Hosting node models: build, wire, start, tick, serve actions, stop.

:class:`ModelHost` is the part of a graph runner that does not talk to the
runner protocol: it owns a graph's :class:`~samdesk_runtime.bus.HeadlessBus`
and one :class:`Member` per graph member, and drives each member's
:class:`~samdesk_contracts.runner.model.NodeModel` through the hooks in
``runner.md`` ("Node model"). Wave 2's runner process loads the graph file,
feeds members and connections in here, maps :class:`RunnerError` codes onto
replies, and publishes what the hooks report (``on_changed``, ``on_output``,
``on_when``, ``on_error``).

Lifecycle of one member:

1. ``add_member``: check the class (``check_model_class``), build it with a
   :class:`ModelContext` whose port is the member's
   :class:`~samdesk_runtime.bus.MemberPort`, then ``restore(state)`` when a
   state is given. A node without a model is ``no_model``; a class that
   breaks the contract, or a constructor or ``restore`` that raises, is
   ``error``. Either still holds cables.
2. ``connect`` the graph's cables.
3. ``start`` (or ``start_member``): ``start()``; arm the logic tick when
   ``tick_hz > 0``; subscribe ``WORK:<member_id>`` when ``address_sink``.
4. ``call`` / ``set_parameters`` while running.
5. ``stop_member`` / ``remove_member`` / ``reload_member`` / ``stop``.

Every model hook runs on the scheduler's loop thread. A hook that raises
after the model is built is reported through ``on_error`` with code
``failed`` and kept as the member's ``error`` text; the member stays ``ok``.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Mapping, Optional

from samdesk_contracts.actions import ActionError
from samdesk_contracts.runner.kinds import ADDRESSING_KINDS
from samdesk_contracts.runner.model import ModelContext, NodeModel, check_model_class
from samdesk_contracts.runner.protocol import (
    E_BAD_REQUEST,
    E_CONFLICT,
    E_FAILED,
    E_NOT_RUNNING,
    E_UNKNOWN_ACTION,
    E_UNKNOWN_MEMBER,
    MEMBER_ERROR,
    MEMBER_NO_MODEL,
    MEMBER_OK,
)
from samdesk_contracts.wire.signal import decode_fields
from samdesk_contracts.wire.work import load_work, parse_work_ref, work_channel

from samdesk_runtime.bus import Cable, HeadlessBus, MemberPort
from samdesk_runtime.errors import RunnerError
from samdesk_runtime.scheduler import Repeating, Scheduler
from samdesk_runtime.subscriptions import Subscription

log = logging.getLogger("samdesk.runtime.host")


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def load_work_message(client: Any, data: Any) -> dict[str, str]:
    """A ``WORK:<member_id>`` message → the ``WORK:<order_id>`` hash it names.

    Runs on the subscriber thread (a ``Scheduler.subscribe`` transform).
    """
    return load_work(client, parse_work_ref(decode_fields(data)))


class Member:
    """One graph member in a host: its model (if any), status, and runtime handles."""

    def __init__(
        self,
        member_id: str,
        node_name: str,
        model_cls: Optional[type[NodeModel]],
        parameters: Mapping[str, Any],
    ) -> None:
        self.member_id = member_id
        self.node_name = node_name
        self.model_cls = model_cls
        self.model: Optional[NodeModel] = None
        self.port: Optional[MemberPort] = None
        self.status = MEMBER_NO_MODEL if model_cls is None else MEMBER_OK
        self.error = ""
        self.started = False
        self.tick_handle: Optional[Repeating] = None
        self.work_subscription: Optional[Subscription] = None
        # The graph's parameter strings as given. A model's own ``parameters()``
        # wins once it is built; this keeps them for a member without one.
        self._given = {str(k): "" if v is None else str(v) for k, v in parameters.items()}

    @property
    def running(self) -> bool:
        return self.status == MEMBER_OK and self.model is not None

    def parameters(self) -> dict[str, str]:
        if self.model is not None:
            return self.model.parameters()
        return dict(self._given)

    def address_pin(self) -> str:
        """The one addressing input pin (``address_sink`` models), or ``""``."""
        if self.model_cls is None:
            return ""
        for pin in self.model_cls.pins:
            if pin.role == "in" and pin.kind in ADDRESSING_KINDS:
                return pin.name
        return ""


class ModelHost:
    """A graph's members and cables on one scheduler.

    Hooks, all called on the loop thread (wave 2 publishes from them):

    - ``on_changed(member_id)``: state, status, or error changed (republish the
      member snapshot; ``runner.md`` coalesces to 100 ms).
    - ``on_output(member_id, pin, value)``: an output value or packet changed.
    - ``on_when(member_id, pin)``: a WHEN output fired.
    - ``on_error(member_id, code, detail)``: a hook raised, a model failed to
      build, or a subscription failed (the ``error`` event).
    """

    def __init__(
        self,
        graph: str,
        scheduler: Scheduler,
        *,
        redis_url: str = "",
        bus: Optional[HeadlessBus] = None,
    ) -> None:
        self.graph = graph
        self.scheduler = scheduler
        self.redis_url = redis_url
        self.bus = bus or HeadlessBus(graph, scheduler=scheduler)
        self._members: dict[str, Member] = {}
        self.on_changed: Optional[Callable[[str], None]] = None
        self.on_output: Optional[Callable[[str, str, Any], None]] = None
        self.on_when: Optional[Callable[[str, str], None]] = None
        self.on_error: Optional[Callable[[str, str, str], None]] = None
        self.bus.on_changed = self._changed
        self.bus.on_output = self._output
        self.bus.on_when = self._when
        self.bus.on_error = self._hook_failed

    # --- hook plumbing ----------------------------------------------------

    def _changed(self, member_id: str) -> None:
        if self.on_changed is not None:
            self.on_changed(member_id)

    def _output(self, member_id: str, pin: str, value: Any) -> None:
        if self.on_output is not None:
            self.on_output(member_id, pin, value)

    def _when(self, member_id: str, pin: str) -> None:
        if self.on_when is not None:
            self.on_when(member_id, pin)

    def _report(self, member_id: str, code: str, detail: str, *, notify: bool = True) -> None:
        member = self._members.get(member_id)
        if member is not None:
            member.error = detail
        log.error("%s: %s", member_id, detail)
        if self.on_error is not None:
            self.on_error(member_id, code, detail)
        if notify:
            self._changed(member_id)

    def _hook_failed(self, member_id: str, where: str, exc: BaseException) -> None:
        log.debug("%s %s raised", member_id, where, exc_info=exc)
        self._report(member_id, E_FAILED, f"{where} raised {_describe(exc)}")

    def _guard(self, member: Member, where: str, fn: Callable[..., Any], *args: Any) -> bool:
        try:
            fn(*args)
            return True
        except Exception as exc:  # noqa: BLE001 - a model bug must not stop the runner
            self._hook_failed(member.member_id, where, exc)
            return False

    # --- members ----------------------------------------------------------

    def member(self, member_id: str) -> Member:
        found = self._members.get(member_id)
        if found is None:
            raise RunnerError(E_UNKNOWN_MEMBER, f"no member {member_id!r} in graph {self.graph!r}")
        return found

    def members(self) -> list[Member]:
        return list(self._members.values())

    def model(self, member_id: str) -> Optional[NodeModel]:
        return self.member(member_id).model

    def add_member(
        self,
        member_id: str,
        node_name: str,
        model_cls: Optional[type[NodeModel]] = None,
        *,
        parameters: Optional[Mapping[str, Any]] = None,
        state: Optional[Mapping[str, Any]] = None,
        start: bool = False,
    ) -> Member:
        """Add a member and build its model (``model_cls=None``: ``no_model``).

        ``state`` is passed to ``restore`` (a runner restart). With
        ``start=True`` the member starts at once (a design ``add_member``).
        Raises ``RunnerError`` (``conflict``) for a member id already there.
        """
        if member_id in self._members:
            raise RunnerError(E_CONFLICT, f"member {member_id} already exists")
        member = Member(member_id, str(node_name or ""), model_cls, parameters or {})
        problems = check_model_class(model_cls) if model_cls is not None else []
        pins = model_cls.pins if model_cls is not None and not problems else None
        member.port = self.bus.add_member(member_id, member.node_name, pins)
        self._members[member_id] = member
        if problems:
            member.status = MEMBER_ERROR
            self._report(member_id, E_FAILED, "; ".join(problems))
        elif model_cls is not None:
            self._build(member, model_cls, member.port, state)
        if start:
            self.start_member(member_id)
        return member

    def _build(
        self,
        member: Member,
        model_cls: type[NodeModel],
        port: MemberPort,
        state: Optional[Mapping[str, Any]],
        parameters: Optional[Mapping[str, Any]] = None,
    ) -> None:
        ctx = ModelContext(
            graph=self.graph,
            member_id=member.member_id,
            port=port,
            parameters=dict(parameters if parameters is not None else member._given),
            redis_url=self.redis_url,
        )
        try:
            model = model_cls(ctx)
            if state is not None:
                model.restore(dict(state))
        except Exception as exc:  # noqa: BLE001
            member.model = None
            member.status = MEMBER_ERROR
            self._report(member.member_id, E_FAILED, f"model failed to build: {_describe(exc)}")
            return
        member.model = model
        member.model_cls = model_cls
        member.status = MEMBER_OK
        member.error = ""
        self.bus.set_sink(member.member_id, model)

    def start(self) -> None:
        """Start every member that is built and not yet started, in the order added."""
        for member in list(self._members.values()):
            if not member.started:
                self.start_member(member.member_id)

    def start_member(self, member_id: str) -> None:
        """``start()``, then the tick (``tick_hz``) and the ``WORK`` subscription (``address_sink``)."""
        member = self.member(member_id)
        if member.started or not member.running:
            return
        model = member.model
        assert model is not None
        member.started = True
        self._guard(member, "start()", model.start)
        hz = float(type(model).tick_hz or 0.0)
        if hz > 0:
            def tick(dt: float, member: Member = member, model: NodeModel = model) -> None:
                if member.model is model and member.started:
                    self._guard(member, "tick()", model.tick, dt)

            member.tick_handle = self.scheduler.call_every(1.0 / hz, tick)
        if type(model).address_sink:
            self._subscribe_work(member, model)
        self._changed(member_id)

    def _subscribe_work(self, member: Member, model: NodeModel) -> None:
        pin = member.address_pin()
        if not self.scheduler.has_redis:
            self._report(member.member_id, E_FAILED, "address_sink needs Redis; this host has none")
            return

        def arrived(fields: Mapping[str, str]) -> None:
            # A hash addressed to another input is not this member's order
            # (the canvas's WORK listener has always dropped it too).
            addressed = str(fields.get("input_id") or "")
            if addressed and addressed != member.member_id:
                return
            if member.model is model and member.started:
                self._guard(member, f"on_address({pin!r})", model.on_address, pin, fields)

        def failed(exc: BaseException) -> None:
            self._report(member.member_id, E_FAILED, f"WORK message dropped: {_describe(exc)}")

        member.work_subscription = self.scheduler.subscribe(
            work_channel(member.member_id), arrived, transform=load_work_message, on_error=failed
        )

    def stop_member(self, member_id: str) -> None:
        """Cancel the tick and the ``WORK`` subscription, call ``stop()``, cancel the member's timers."""
        member = self.member(member_id)
        if member.tick_handle is not None:
            member.tick_handle.cancel()
            member.tick_handle = None
        if member.work_subscription is not None:
            member.work_subscription.cancel()
            member.work_subscription = None
        if member.started and member.model is not None:
            self._guard(member, "stop()", member.model.stop)
        member.started = False

    def stop(self) -> None:
        """Stop every member (runner stop or exit). Cables and values stay."""
        for member_id in list(self._members):
            self.stop_member(member_id)

    def remove_member(self, member_id: str) -> list[Cable]:
        """Stop the member, cut its cables, and drop it. Returns the cables cut."""
        self.stop_member(member_id)
        cut = self.bus.remove_member(member_id)
        del self._members[member_id]
        return cut

    def reload_member(
        self, member_id: str, model_cls: Optional[type[NodeModel]]
    ) -> tuple[Member, list[Cable]]:
        """Rebuild a member from a (re-imported) class, keeping its state and cables.

        ``state()``, ``stop()``, build the new class, ``restore(state)``,
        ``start()`` when the old one was started, then each value input is
        replayed (``on_value`` with its current value). Cables to pins the new
        class no longer declares, or declares with another kind, are cut and
        returned. Parameters carry over.
        """
        member = self.member(member_id)
        was_started = member.started
        state: Optional[dict[str, Any]] = None
        if member.running and member.model is not None:
            try:
                state = member.model.state()
            except Exception as exc:  # noqa: BLE001
                self._hook_failed(member_id, "state()", exc)
        parameters = member.parameters()
        self.stop_member(member_id)
        member._given = dict(parameters)
        member.model = None
        problems = check_model_class(model_cls) if model_cls is not None else []
        pins = model_cls.pins if model_cls is not None and not problems else None
        port, cut = self.bus.redeclare(member_id, pins)
        member.port = port
        member.model_cls = model_cls
        member.error = ""
        if model_cls is None:
            member.status = MEMBER_NO_MODEL
        elif problems:
            member.status = MEMBER_ERROR
            self._report(member_id, E_FAILED, "; ".join(problems))
        else:
            self._build(member, model_cls, port, state, parameters)
        if was_started and member.running:
            self.start_member(member_id)
            self.bus.replay_inputs(member_id)
        self._changed(member_id)
        return member, cut

    # --- cables -----------------------------------------------------------

    def connect(self, connection: Mapping[str, Any] | Cable) -> bool:
        """Seat a cable (``HeadlessBus.connect``). Raises ``RunnerError``."""
        return self.bus.connect(connection)

    def disconnect(self, connection: Mapping[str, Any] | Cable) -> bool:
        return self.bus.disconnect(connection)

    # --- actions and parameters --------------------------------------------

    def call(self, member_id: str, action: str, args: Optional[Mapping[str, Any]] = None) -> Any:
        """Run a public action or view input on the loop (``RUNNER:ACTION`` ``call``).

        Errors (``RunnerError.code``): ``unknown_member``, ``not_running``
        (``no_model`` / ``error``), ``unknown_action``, ``bad_request``
        (arguments; the detail names what is accepted), ``failed`` (the
        method raised).
        """
        member = self.member(member_id)
        if not member.running or member.model is None:
            raise RunnerError(
                E_NOT_RUNNING,
                f"{member.node_name or member_id} has no working model ({member.status})",
            )
        model = member.model
        if model.find(action) is None:
            known = ", ".join(a.name for a in (*model.actions, *model.inputs)) or "none"
            raise RunnerError(
                E_UNKNOWN_ACTION,
                f"{member.node_name} has no action {action!r}. Actions: {known}.",
            )
        try:
            return model.call(action, args)
        except ActionError as exc:
            raise RunnerError(E_BAD_REQUEST, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - the method raised
            detail = f"{action} raised {_describe(exc)}"
            self._report(member_id, E_FAILED, detail)
            raise RunnerError(E_FAILED, detail) from exc

    def set_parameters(self, member_id: str, values: Mapping[str, Any]) -> dict[str, str]:
        """``model.set_parameters`` (design ``set_parameters``). Returns what changed.

        Unknown names are ``bad_request``; a member without a working model is
        ``not_running`` (it has no declarations to check names against).
        """
        member = self.member(member_id)
        if not values:
            raise RunnerError(E_BAD_REQUEST, "set_parameters needs at least one parameter")
        if not member.running or member.model is None:
            raise RunnerError(
                E_NOT_RUNNING,
                f"{member.node_name or member_id} has no working model ({member.status})",
            )
        try:
            return member.model.set_parameters(values)
        except ValueError as exc:
            raise RunnerError(E_BAD_REQUEST, str(exc)) from exc

    def set_raw_parameters(self, member_id: str, values: Mapping[str, Any]) -> dict[str, str]:
        """Keep graph parameter strings for a member with no working model. Returns what changed.

        A ``no_model`` or ``error`` member has no declarations to check names
        against, so the strings are kept as given (the runner writes them to
        the graph file, and a model built later gets them in its context).
        A member with a working model is refused (``conflict``): use
        :meth:`set_parameters`.
        """
        member = self.member(member_id)
        if member.running:
            raise RunnerError(E_CONFLICT, f"{member.node_name} has a model; use set_parameters")
        changed = {
            str(k): "" if v is None else str(v)
            for k, v in values.items()
            if member._given.get(str(k)) != ("" if v is None else str(v))
        }
        member._given.update(changed)
        if changed:
            self._changed(member_id)
        return changed

    # --- snapshots ----------------------------------------------------------

    def snapshot(self, member_id: str) -> dict[str, Any]:
        """What a member snapshot needs: ``node_name``, ``status``, ``state``, ``outputs``, ``parameters``, ``error``.

        Wave 2 adds ``graph``, ``member_id``, and ``backends`` and builds a
        ``protocol.MemberSnapshot`` from it. A ``state()`` that raises is
        reported and the snapshot carries ``{}``.
        """
        member = self.member(member_id)
        state: dict[str, Any] = {}
        if member.running and member.model is not None:
            try:
                state = dict(member.model.state())
            except Exception as exc:  # noqa: BLE001
                # No on_changed here: a publisher calling snapshot() from that
                # hook would loop on a state() that keeps raising.
                self._report(member_id, E_FAILED, f"state() raised {_describe(exc)}", notify=False)
        return {
            "member_id": member_id,
            "node_name": member.node_name,
            "status": member.status,
            "state": state,
            "outputs": self.bus.outputs(member_id),
            "parameters": member.parameters(),
            "error": member.error,
        }
