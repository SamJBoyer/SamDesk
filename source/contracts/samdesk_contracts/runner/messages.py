"""Builders and parsers for every runner message.

A builder returns the string field map a client ``XADD``s or ``HSET``s. A
parser accepts that map (or the same map with bytes, the way Redis hands it
back) and returns the same value. Unknown fields are ignored on the way in
and counted by :func:`canonical_request` for idempotency.

The graph file helpers at the bottom write the member and connection objects
the canvas already saves. They are not a second graph loader.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from samdesk_contracts.parameters import parameters_to_json
from samdesk_contracts.runner.kinds import canonical_kind, seat_pin_name
from samdesk_contracts.runner.protocol import (
    ABSENT,
    ACTION_OP,
    BACKEND_OPS,
    CONTROL_OPS,
    DESIGN_OPS,
    ERR_CORRELATION_CONFLICT,
    ERR_INPUT_TAKEN,
    ERR_KIND_MISMATCH,
    ERR_TIMEOUT,
    ERR_UNKNOWN_PIN,
    EVENT_KINDS,
    GRAPH_STATUSES,
    HEARTBEAT_STATUSES,
    IDEMPOTENCY_TTL_SEC,
    LIFECYCLE_OPS,
    MEMBER_TYPE,
    PROTOCOL_VERSION,
    RunnerProtocolError,
    action_name,
    canonical_request,
    command_header,
    command_parts,
    correlation_id_text,
    dumps,
    emit_fields,
    error_code,
    fault_detail,
    field_map,
    finite_number,
    graph_name,
    json_ready,
    member_id_text,
    nickname_text,
    node_name_text,
    note,
    one_of,
    op_token,
    optional_number,
    parameters_field,
    parse_members,
    parse_object,
    parse_parameters_field,
    parse_position,
    parse_result,
    pid_text,
    pin_name,
    position_field,
    require_version,
    result_field,
    strict_parameters,
    timestamp_text,
    unique_id_text,
)

_PID_WHEN = frozenset({"running", "reloading", "stopping"})
_PRESENT = "present"
_ADDED = "added"


def _require_bool(text: str, what: str) -> bool:
    if text not in {"true", "false"}:
        raise RunnerProtocolError(f"{what} must be true or false")
    return text == "true"


def _number_field(value: float | None, what: str) -> str:
    if value is None:
        return ""
    return dumps(finite_number(value, what))


def _copy_map(values: Mapping[str, Any] | None) -> dict[str, Any]:
    if values is None:
        return {}
    if not isinstance(values, Mapping):
        raise RunnerProtocolError("value is not an object")
    ready = json_ready(dict(values))
    if not isinstance(ready, dict):
        raise RunnerProtocolError("value is not an object")
    return ready


@dataclass(frozen=True)
class LifecycleCommand:
    """``RUNNER:LIFECYCLE``. Canvas to Supervisor: start, stop, or reload one graph.

    ``start`` of a graph that is already running succeeds and keeps the process.
    ``stop`` of a graph that is already stopped succeeds. ``reload`` of a graph
    that is not running fails with ``not_running``; it does not start one.
    """

    op: str
    graph: str
    correlation_id: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "op", one_of("op", self.op, LIFECYCLE_OPS))
        object.__setattr__(self, "graph", graph_name(self.graph))
        object.__setattr__(self, "correlation_id", correlation_id_text(self.correlation_id))

    def fields(self) -> dict[str, str]:
        return emit_fields(command_header(self.op, self.graph, self.correlation_id))

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> "LifecycleCommand":
        data, op, graph, correlation_id = command_parts(fields, LIFECYCLE_OPS)
        del data
        return cls(op=op, graph=graph, correlation_id=correlation_id)


@dataclass(frozen=True)
class ControlCommand:
    """``RUNNER:CONTROL:<graph>``. Supervisor to the runner: reload or stop in process.

    Reload is not a kill. The runner re-imports models and rebuilds, and the
    back-ends it already asked for stay up. Stop asks the runner to exit;
    the Supervisor tree-kills it after ``STOP_GRACE_SEC`` if it is still there.
    """

    op: str
    graph: str
    correlation_id: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "op", one_of("op", self.op, CONTROL_OPS))
        object.__setattr__(self, "graph", graph_name(self.graph))
        object.__setattr__(self, "correlation_id", correlation_id_text(self.correlation_id))

    def fields(self) -> dict[str, str]:
        return emit_fields(command_header(self.op, self.graph, self.correlation_id))

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> "ControlCommand":
        _data, op, graph, correlation_id = command_parts(fields, CONTROL_OPS)
        return cls(op=op, graph=graph, correlation_id=correlation_id)


@dataclass(frozen=True)
class BackendRequest:
    """``RUNNER:BACKEND``. Runner to Supervisor: launch or stop one member back-end.

    The runner never spawns the process. ``launch`` sends ``unique_id`` empty;
    the Supervisor allocates it and returns it on the reply. ``stop`` names
    that id. ``parameters`` uses the same JSON as ``SAMDESK_PARAMETERS``
    (``""`` when empty). The Supervisor writes ``MEMBER_ID`` and ``GRAPH``
    onto that object from this message's ``member_id`` and ``graph``.
    """

    op: str
    graph: str
    correlation_id: str
    member_id: str
    node_endpoint: str
    unique_id: str = ""
    parameters: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        op = one_of("op", self.op, BACKEND_OPS)
        object.__setattr__(self, "op", op)
        object.__setattr__(self, "graph", graph_name(self.graph))
        object.__setattr__(self, "correlation_id", correlation_id_text(self.correlation_id))
        object.__setattr__(self, "member_id", member_id_text(self.member_id))
        object.__setattr__(self, "node_endpoint", node_name_text(self.node_endpoint))
        object.__setattr__(
            self, "unique_id", unique_id_text(self.unique_id, required=op == "stop")
        )
        if op == "launch" and self.unique_id:
            raise RunnerProtocolError("launch unique_id must be empty")
        object.__setattr__(self, "parameters", strict_parameters(self.parameters))

    def fields(self) -> dict[str, str]:
        body = command_header(self.op, self.graph, self.correlation_id)
        body.update(
            {
                "member_id": self.member_id,
                "node_endpoint": self.node_endpoint,
                "unique_id": self.unique_id,
                "parameters": parameters_to_json(self.parameters),
            }
        )
        return emit_fields(body)

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> "BackendRequest":
        data, op, graph, correlation_id = command_parts(fields, BACKEND_OPS)
        parameters = parse_parameters_field(data.get("parameters", ""), required=False)
        return cls(
            op=op,
            graph=graph,
            correlation_id=correlation_id,
            member_id=data.get("member_id", ""),
            node_endpoint=data.get("node_endpoint", ""),
            unique_id=data.get("unique_id", ""),
            parameters=parameters or {},
        )


@dataclass(frozen=True)
class DesignCommand:
    """``RUNNER:DESIGN:<graph>``. Canvas to the runner. Not an operator action.

    Every field is present on the wire. ``""`` means the field is not part of
    this op. ``parameters`` of ``""`` means the op carries none; ``"{}"`` means
    an empty object, which is how ``set_parameters`` clears a member.

    ``kind`` is stored as the live kind (``where`` becomes ``task``). Pin names
    are stored as sent. The runner seats them with :func:`seat_pin_name` when
    it applies the command, the same way the canvas seats a saved end.
    """

    op: str
    graph: str
    correlation_id: str
    member_id: str = ""
    node_name: str = ""
    nickname: str = ""
    src_member: str = ""
    src_pin: str = ""
    dst_member: str = ""
    dst_pin: str = ""
    kind: str = ""
    parameters: dict[str, str] | None = None
    position: tuple[float, float] | None = None
    width: float | None = None
    height: float | None = None

    def __post_init__(self) -> None:
        op = one_of("op", self.op, DESIGN_OPS)
        kind = canonical_kind(self.kind) if str(self.kind or "").strip() else ""
        position = self.position
        if position is not None:
            if len(tuple(position)) != 2:
                raise RunnerProtocolError("position is not a pair of numbers")
            position = (
                finite_number(position[0], "position"),
                finite_number(position[1], "position"),
            )
        object.__setattr__(self, "op", op)
        object.__setattr__(self, "graph", graph_name(self.graph))
        object.__setattr__(self, "correlation_id", correlation_id_text(self.correlation_id))
        object.__setattr__(self, "member_id", member_id_text(self.member_id) if self.member_id else "")
        object.__setattr__(
            self, "node_name", node_name_text(self.node_name) if str(self.node_name or "").strip() else ""
        )
        object.__setattr__(self, "nickname", nickname_text(self.nickname))
        object.__setattr__(
            self, "src_member", member_id_text(self.src_member) if self.src_member else ""
        )
        object.__setattr__(self, "src_pin", pin_name(self.src_pin) if str(self.src_pin or "").strip() else "")
        object.__setattr__(
            self, "dst_member", member_id_text(self.dst_member) if self.dst_member else ""
        )
        object.__setattr__(self, "dst_pin", pin_name(self.dst_pin) if str(self.dst_pin or "").strip() else "")
        object.__setattr__(self, "kind", kind)
        object.__setattr__(
            self,
            "parameters",
            None if self.parameters is None else strict_parameters(self.parameters),
        )
        object.__setattr__(self, "position", position)
        object.__setattr__(
            self, "width", None if self.width is None else finite_number(self.width, "width")
        )
        object.__setattr__(
            self, "height", None if self.height is None else finite_number(self.height, "height")
        )
        self._check_shape()

    def _check_shape(self) -> None:
        op = self.op
        if op == "add_member":
            self._need("member_id", "node_name")
            self._forbid("kind")
            self._forbid_cable()
        elif op == "remove_member":
            self._need("member_id")
            self._forbid(
                "node_name", "nickname", "kind", "parameters", "position", "width", "height"
            )
            self._forbid_cable()
        elif op in {"connect", "disconnect"}:
            self._need("src_member", "src_pin", "dst_member", "dst_pin")
            if op == "connect" and not self.kind:
                raise RunnerProtocolError("connect requires kind")
            self._forbid("member_id", "node_name", "nickname", "parameters", "position", "width", "height")
        elif op == "set_parameters":
            self._need("member_id")
            if self.parameters is None:
                raise RunnerProtocolError("parameters are required")
            self._forbid("node_name", "nickname", "kind", "position", "width", "height")
            self._forbid_cable()
        elif op == "place":
            self._need("member_id", "position")
            self._forbid("node_name", "nickname", "kind", "parameters")
            self._forbid_cable()
        elif op == "save":
            self._forbid(
                "member_id",
                "node_name",
                "nickname",
                "kind",
                "parameters",
                "position",
                "width",
                "height",
            )
            self._forbid_cable()

    def _need(self, *names: str) -> None:
        missing = [name for name in names if getattr(self, name) in ("", None)]
        if missing:
            raise RunnerProtocolError(f"{self.op} requires {', '.join(missing)}")

    def _forbid(self, *names: str) -> None:
        present = [name for name in names if getattr(self, name) not in ("", None)]
        if present:
            raise RunnerProtocolError(f"{self.op} does not take {', '.join(present)}")

    def _forbid_cable(self) -> None:
        self._forbid("src_member", "src_pin", "dst_member", "dst_pin")

    def fields(self) -> dict[str, str]:
        body = command_header(self.op, self.graph, self.correlation_id)
        body.update(
            {
                "member_id": self.member_id,
                "node_name": self.node_name,
                "nickname": self.nickname,
                "src_member": self.src_member,
                "src_pin": self.src_pin,
                "dst_member": self.dst_member,
                "dst_pin": self.dst_pin,
                "kind": self.kind,
                "parameters": parameters_field(self.parameters),
                "position": position_field(self.position),
                "width": _number_field(self.width, "width"),
                "height": _number_field(self.height, "height"),
            }
        )
        return emit_fields(body)

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> "DesignCommand":
        data, op, graph, correlation_id = command_parts(fields, DESIGN_OPS)
        required_params = op == "set_parameters"
        return cls(
            op=op,
            graph=graph,
            correlation_id=correlation_id,
            member_id=data.get("member_id", ""),
            node_name=data.get("node_name", ""),
            nickname=data.get("nickname", ""),
            src_member=data.get("src_member", ""),
            src_pin=data.get("src_pin", ""),
            dst_member=data.get("dst_member", ""),
            dst_pin=data.get("dst_pin", ""),
            kind=data.get("kind", ""),
            parameters=parse_parameters_field(data.get("parameters", ""), required=required_params),
            position=parse_position(data.get("position", "")),
            width=optional_number(data.get("width", ""), "width"),
            height=optional_number(data.get("height", ""), "height"),
        )


@dataclass(frozen=True)
class ActionRequest:
    """``RUNNER:ACTION:<graph>``. One operator call, separate from design and lifecycle.

    ``action`` is the ``NodeAction`` name. ``args`` is a JSON object, ``{}``
    when the call takes nothing. The runner invokes
    ``fn(tag_prefix(member_id), **args)``.
    """

    graph: str
    correlation_id: str
    member_id: str
    action: str
    args: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "graph", graph_name(self.graph))
        object.__setattr__(self, "correlation_id", correlation_id_text(self.correlation_id))
        object.__setattr__(self, "member_id", member_id_text(self.member_id))
        object.__setattr__(self, "action", action_name(self.action))
        object.__setattr__(self, "args", _copy_map(self.args))

    def fields(self) -> dict[str, str]:
        body = command_header(ACTION_OP, self.graph, self.correlation_id)
        body.update(
            {
                "member_id": self.member_id,
                "action": self.action,
                "args": dumps(self.args),
            }
        )
        return emit_fields(body)

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> "ActionRequest":
        data, op, graph, correlation_id = command_parts(fields, (ACTION_OP,))
        del op
        args = parse_object(data.get("args", ""), "args")
        return cls(
            graph=graph,
            correlation_id=correlation_id,
            member_id=data.get("member_id", ""),
            action=data.get("action", ""),
            args=args,
        )


@dataclass(frozen=True)
class RunnerReply:
    """One entry on ``RUNNER:REPLY:<correlation_id>``.

    ``result`` of :data:`ABSENT` is the empty field. JSON ``null`` is ``None``.
    ``ok`` false carries an error token. The key expires after ``REPLY_TTL_SEC``.
    """

    correlation_id: str
    graph: str
    op: str
    ok: bool
    error: str = ""
    detail: str = ""
    result: Any = ABSENT

    def __post_init__(self) -> None:
        if not isinstance(self.ok, bool):
            raise RunnerProtocolError("ok must be true or false")
        error = error_code(self.error, required=not self.ok)
        if self.ok and error:
            raise RunnerProtocolError("a successful reply has no error code")
        result = ABSENT if self.result is ABSENT else json_ready(self.result)
        object.__setattr__(self, "correlation_id", correlation_id_text(self.correlation_id))
        object.__setattr__(self, "graph", graph_name(self.graph))
        object.__setattr__(self, "op", op_token(self.op))
        object.__setattr__(self, "error", error)
        object.__setattr__(self, "detail", note(self.detail))
        object.__setattr__(self, "result", result)

    def fields(self) -> dict[str, str]:
        return emit_fields(
            {
                "v": PROTOCOL_VERSION,
                "correlation_id": self.correlation_id,
                "graph": self.graph,
                "op": self.op,
                "ok": "true" if self.ok else "false",
                "error": self.error,
                "detail": self.detail,
                "result": result_field(self.result),
            }
        )

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> "RunnerReply":
        data = field_map(fields)
        require_version(data)
        return cls(
            correlation_id=data.get("correlation_id", ""),
            graph=data.get("graph", ""),
            op=data.get("op", ""),
            ok=_require_bool(data.get("ok", ""), "ok"),
            error=data.get("error", ""),
            detail=data.get("detail", ""),
            result=parse_result(data.get("result", "")),
        )


def timed_out(graph: str, op: str, correlation_id: str) -> RunnerReply:
    """What the caller records when ``XREAD BLOCK`` returns before a reply.

    The command may still be applied. A retry uses the same correlation id.
    """
    return RunnerReply(
        correlation_id=correlation_id,
        graph=graph,
        op=op,
        ok=False,
        error=ERR_TIMEOUT,
        detail="no reply before the deadline",
    )


@dataclass(frozen=True)
class GraphSnapshot:
    """Hash ``RUNNER:STATE:<graph>``. The runner writes it; the Supervisor writes ``stopped``."""

    graph: str
    status: str
    updated_at: str
    detail: str = ""
    members: tuple[str, ...] = ()
    pid: str = ""

    def __post_init__(self) -> None:
        status = one_of("status", self.status, tuple(sorted(GRAPH_STATUSES)))
        object.__setattr__(self, "graph", graph_name(self.graph))
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "updated_at", timestamp_text(self.updated_at))
        object.__setattr__(self, "detail", note(self.detail))
        object.__setattr__(self, "members", tuple(member_id_text(item) for item in self.members))
        object.__setattr__(self, "pid", pid_text(self.pid, required=status in _PID_WHEN))
        if len(set(self.members)) != len(self.members):
            raise RunnerProtocolError("duplicate member")

    def fields(self) -> dict[str, str]:
        return emit_fields(
            {
                "v": PROTOCOL_VERSION,
                "graph": self.graph,
                "status": self.status,
                "updated_at": self.updated_at,
                "detail": self.detail,
                "members": dumps(list(self.members)) if self.members else "",
                "pid": self.pid,
            }
        )

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> "GraphSnapshot":
        data = field_map(fields)
        require_version(data)
        return cls(
            graph=data.get("graph", ""),
            status=data.get("status", ""),
            updated_at=data.get("updated_at", ""),
            detail=data.get("detail", ""),
            members=parse_members(data.get("members", "")),
            pid=data.get("pid", ""),
        )


def state_envelope(
    model_state: Mapping[str, Any],
    outputs: Mapping[str, Any],
    when: Mapping[str, str],
) -> dict[str, Any]:
    """The ``state`` field of a member hash: model data, latest outputs, WHEN times.

    ``restore`` receives ``model`` only. ``outputs`` and ``when`` belong to the
    runner, so a view can draw cable brightness without the model storing it.
    """
    if (
        not isinstance(model_state, Mapping)
        or not isinstance(outputs, Mapping)
        or not isinstance(when, Mapping)
    ):
        raise RunnerProtocolError("state envelope needs model, outputs, and when objects")
    model = json_ready(dict(model_state))
    if not isinstance(model, dict):
        raise RunnerProtocolError("state.model is not an object")
    outs: dict[str, Any] = {}
    for key, value in outputs.items():
        outs[pin_name(key)] = json_ready(value)
    pulses: dict[str, str] = {}
    for key, value in when.items():
        pin = pin_name(key)
        if not isinstance(value, str):
            raise RunnerProtocolError(f"when.{pin} is not a timestamp")
        pulses[pin] = timestamp_text(value)
    return {"model": model, "outputs": outs, "when": pulses}


def split_state_envelope(
    document: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    """``(model, outputs, when)`` from a member ``state`` object."""
    if not isinstance(document, Mapping):
        raise RunnerProtocolError("state is not an object")
    parts: list[Any] = []
    for key in ("model", "outputs", "when"):
        part = document.get(key)
        if not isinstance(part, Mapping):
            raise RunnerProtocolError(f"state.{key} is not an object")
        parts.append(dict(part))
    return parts[0], parts[1], parts[2]


@dataclass(frozen=True)
class MemberSnapshot:
    """Hash ``RUNNER:STATE:<graph>:<member_id>``.

    ``state`` is the envelope from :func:`state_envelope`. ``parameters`` is
    the member's saved kvps, encoded like a launch (``""`` when empty).
    """

    graph: str
    member_id: str
    node_name: str
    updated_at: str
    state: dict[str, Any]
    parameters: dict[str, str] = field(default_factory=dict)
    nickname: str = ""
    detail: str = ""

    def __post_init__(self) -> None:
        model, outputs, when = split_state_envelope(self.state)
        object.__setattr__(self, "graph", graph_name(self.graph))
        object.__setattr__(self, "member_id", member_id_text(self.member_id))
        object.__setattr__(self, "node_name", node_name_text(self.node_name))
        object.__setattr__(self, "updated_at", timestamp_text(self.updated_at))
        object.__setattr__(self, "state", state_envelope(model, outputs, when))
        object.__setattr__(self, "parameters", strict_parameters(self.parameters))
        object.__setattr__(self, "nickname", nickname_text(self.nickname))
        object.__setattr__(self, "detail", note(self.detail))

    @property
    def model_state(self) -> dict[str, Any]:
        return dict(self.state["model"])

    @property
    def outputs(self) -> dict[str, Any]:
        return dict(self.state["outputs"])

    @property
    def when(self) -> dict[str, str]:
        return dict(self.state["when"])

    def fields(self) -> dict[str, str]:
        return emit_fields(
            {
                "v": PROTOCOL_VERSION,
                "graph": self.graph,
                "member_id": self.member_id,
                "node_name": self.node_name,
                "nickname": self.nickname,
                "updated_at": self.updated_at,
                "state": dumps(self.state),
                "parameters": parameters_to_json(self.parameters),
                "detail": self.detail,
            }
        )

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> "MemberSnapshot":
        data = field_map(fields)
        require_version(data)
        parameters = parse_parameters_field(data.get("parameters", ""), required=False)
        return cls(
            graph=data.get("graph", ""),
            member_id=data.get("member_id", ""),
            node_name=data.get("node_name", ""),
            updated_at=data.get("updated_at", ""),
            state=parse_object(data.get("state", ""), "state"),
            parameters=parameters or {},
            nickname=data.get("nickname", ""),
            detail=data.get("detail", ""),
        )


def pin_event_payload(pin: str) -> dict[str, str]:
    """Payload of a ``value`` or ``when`` event. The value itself stays in the hash."""
    return {"pin": pin_name(pin)}


def address_event_payload(pin: str, order_id: str, input_id: str) -> dict[str, str]:
    """Payload of an ``address`` event: which order landed, not the order body."""
    return {
        "pin": pin_name(pin),
        "order_id": member_id_text(order_id),
        "input_id": member_id_text(input_id),
    }


def state_event_payload(updated_at: str) -> dict[str, str]:
    return {"updated_at": timestamp_text(updated_at)}


@dataclass(frozen=True)
class RunnerEvent:
    """One entry on ``RUNNER:EVENT:<graph>``. A hint. The state hash is authoritative.

    Viewers ``XREAD`` from ``$`` after ``HGETALL``. There is no consumer group.
    ``value`` and ``when`` payloads are ``{"pin"}``. ``address`` adds
    ``order_id`` and ``input_id``. ``state`` is ``{"updated_at"}``.
    """

    graph: str
    kind: str
    at: str
    member_id: str = ""
    pin: str = ""
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        kind = one_of("kind", self.kind, tuple(sorted(EVENT_KINDS)))
        member = member_id_text(self.member_id) if str(self.member_id or "").strip() else ""
        pin = pin_name(self.pin) if str(self.pin or "").strip() else ""
        payload = _copy_map(self.payload)
        object.__setattr__(self, "graph", graph_name(self.graph))
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "at", timestamp_text(self.at))
        object.__setattr__(self, "member_id", member)
        object.__setattr__(self, "pin", pin)
        object.__setattr__(self, "payload", _event_payload(kind, member, pin, payload))

    def fields(self) -> dict[str, str]:
        return emit_fields(
            {
                "v": PROTOCOL_VERSION,
                "graph": self.graph,
                "kind": self.kind,
                "at": self.at,
                "member_id": self.member_id,
                "pin": self.pin,
                "payload": dumps(self.payload) if self.payload else "",
            }
        )

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> "RunnerEvent":
        data = field_map(fields)
        require_version(data)
        raw = data.get("payload", "")
        payload = parse_object(raw, "payload") if raw else {}
        return cls(
            graph=data.get("graph", ""),
            kind=data.get("kind", ""),
            at=data.get("at", ""),
            member_id=data.get("member_id", ""),
            pin=data.get("pin", ""),
            payload=payload,
        )


def _event_payload(kind: str, member: str, pin: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    if kind in {"state", "when", "value", "address"} and not member:
        raise RunnerProtocolError(f"{kind} requires member_id")
    if kind in {"when", "value", "address"} and not pin:
        raise RunnerProtocolError(f"{kind} requires pin")
    if kind == "state":
        if pin:
            raise RunnerProtocolError("state does not take pin")
        updated = payload.get("updated_at")
        if not isinstance(updated, str):
            raise RunnerProtocolError("state payload needs updated_at")
        return state_event_payload(updated)
    if kind in {"when", "value"}:
        if set(payload) != {"pin"}:
            raise RunnerProtocolError(f"{kind} payload is {{\"pin\"}}")
        found = pin_event_payload(str(payload["pin"]))
        if found["pin"] != pin:
            raise RunnerProtocolError(f"{kind} payload pin does not match")
        return found
    if kind == "address":
        if set(payload) != {"pin", "order_id", "input_id"}:
            raise RunnerProtocolError("address payload needs pin, order_id, input_id")
        found = address_event_payload(
            str(payload["pin"]), str(payload["order_id"]), str(payload["input_id"])
        )
        if found["pin"] != pin:
            raise RunnerProtocolError("address payload pin does not match")
        return found
    if kind == "error":
        code = payload.get("code")
        detail = payload.get("detail")
        if set(payload) != {"code", "detail"}:
            raise RunnerProtocolError("error payload takes code and detail")
        if not isinstance(detail, str):
            raise RunnerProtocolError("error payload needs detail")
        return {"code": error_code(code, required=True), "detail": fault_detail(detail)}
    if pin:
        raise RunnerProtocolError("lifecycle does not take pin")
    status = payload.get("status")
    if set(payload) - {"status", "detail"}:
        raise RunnerProtocolError("lifecycle payload takes status and detail")
    body: dict[str, Any] = {"status": one_of("status", str(status or ""), tuple(sorted(GRAPH_STATUSES)))}
    if "detail" in payload:
        body["detail"] = note(payload.get("detail"))
    return body


@dataclass(frozen=True)
class RunnerHeartbeat:
    """Hash ``RUNNER:HB:<graph>``, TTL ``HEARTBEAT_TTL_SEC``, refreshed every 5s.

    The Supervisor deletes it on stop. A missing key after ``HEARTBEAT_GRACE_SEC``
    means the runner died.
    """

    graph: str
    status: str
    beat_at: str
    pid: str = ""

    def __post_init__(self) -> None:
        status = one_of("status", self.status, tuple(sorted(HEARTBEAT_STATUSES)))
        object.__setattr__(self, "graph", graph_name(self.graph))
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "beat_at", timestamp_text(self.beat_at))
        object.__setattr__(self, "pid", pid_text(self.pid, required=status in _PID_WHEN))

    def fields(self) -> dict[str, str]:
        return emit_fields(
            {
                "v": PROTOCOL_VERSION,
                "graph": self.graph,
                "pid": self.pid,
                "status": self.status,
                "beat_at": self.beat_at,
            }
        )

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> "RunnerHeartbeat":
        data = field_map(fields)
        require_version(data)
        return cls(
            graph=data.get("graph", ""),
            pid=data.get("pid", ""),
            status=data.get("status", ""),
            beat_at=data.get("beat_at", ""),
        )


@dataclass(frozen=True)
class RunnerFault:
    """One entry on ``RUNNER:ERROR:<graph>``. The runner and the Supervisor both write it.

    ``code`` is a token. A code this version does not list is still accepted,
    so a later writer can add one without a protocol break. A sentence is not
    a code. Redis being down cannot be written here: log ``Redis down`` instead.
    """

    graph: str
    code: str
    detail: str
    at: str
    member_id: str = ""
    correlation_id: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "graph", graph_name(self.graph))
        object.__setattr__(self, "code", error_code(self.code, required=True))
        object.__setattr__(self, "detail", fault_detail(self.detail))
        object.__setattr__(self, "at", timestamp_text(self.at))
        object.__setattr__(
            self, "member_id", member_id_text(self.member_id) if str(self.member_id or "").strip() else ""
        )
        object.__setattr__(
            self,
            "correlation_id",
            correlation_id_text(self.correlation_id) if str(self.correlation_id or "").strip() else "",
        )

    def fields(self) -> dict[str, str]:
        return emit_fields(
            {
                "v": PROTOCOL_VERSION,
                "graph": self.graph,
                "code": self.code,
                "detail": self.detail,
                "at": self.at,
                "member_id": self.member_id,
                "correlation_id": self.correlation_id,
            }
        )

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> "RunnerFault":
        data = field_map(fields)
        require_version(data)
        return cls(
            graph=data.get("graph", ""),
            code=data.get("code", ""),
            detail=data.get("detail", ""),
            at=data.get("at", ""),
            member_id=data.get("member_id", ""),
            correlation_id=data.get("correlation_id", ""),
        )


@dataclass(frozen=True)
class BeginDecision:
    """What :meth:`ReplyMemory.begin` tells the consumer to do with one request."""

    action: str
    reply: RunnerReply | None = None

    def __post_init__(self) -> None:
        if self.action not in {"run", "wait", "replay"}:
            raise RunnerProtocolError(f"decision {self.action!r} is not run, wait, or replay")
        if self.action == "replay" and self.reply is None:
            raise RunnerProtocolError("replay needs a reply")
        if self.action != "replay" and self.reply is not None:
            raise RunnerProtocolError("only replay carries a reply")


class ReplyMemory:
    """Process-local idempotency for one consumer. Not a Redis key.

    The first ``begin`` for a correlation id returns ``run``. A second begin
    with the same canonical body returns ``wait`` while the first is in flight
    and ``replay`` after ``finish``. A different body is ``correlation_conflict``.
    The row lives ``IDEMPOTENCY_TTL_SEC`` from the first begin and is not
    refreshed by a replay. After it expires, a retry can run again: an
    in-flight row that expires is the double-run window.
    """

    def __init__(self, *, ttl: float = IDEMPOTENCY_TTL_SEC, clock: Any = None) -> None:
        if ttl <= 0:
            raise RunnerProtocolError("idempotency ttl must be positive")
        self.ttl = float(ttl)
        self._clock = clock or time.monotonic
        self._rows: dict[str, tuple[str, float, RunnerReply | None]] = {}

    def begin(self, correlation_id: str, fields: Mapping[str, Any]) -> BeginDecision:
        self._expire()
        cid = correlation_id_text(correlation_id)
        body = _canonical(fields)
        row = self._rows.get(cid)
        if row is None:
            self._rows[cid] = (body, float(self._clock()), None)
            return BeginDecision("run")
        stored, _at, reply = row
        if stored != body:
            raise RunnerProtocolError(
                f"correlation_id {cid} was used for a different request",
                code=ERR_CORRELATION_CONFLICT,
            )
        if reply is None:
            return BeginDecision("wait")
        return BeginDecision("replay", reply)

    def finish(self, correlation_id: str, reply: RunnerReply) -> None:
        self._expire()
        cid = correlation_id_text(correlation_id)
        row = self._rows.get(cid)
        if row is None:
            raise RunnerProtocolError(f"correlation_id {cid} is not in flight")
        body, at, existing = row
        if existing is not None:
            raise RunnerProtocolError(f"correlation_id {cid} already finished")
        if reply.correlation_id != cid:
            raise RunnerProtocolError("reply correlation_id does not match")
        self._rows[cid] = (body, at, reply)

    def _expire(self) -> None:
        now = float(self._clock())
        dead = [cid for cid, (_body, at, _reply) in self._rows.items() if now - at > self.ttl]
        for cid in dead:
            del self._rows[cid]


def _canonical(fields: Mapping[str, Any]) -> str:
    return canonical_request(fields)


def member_record(
    *,
    member_id: str,
    node_name: str,
    position: tuple[float, float] | None = None,
    nickname: str = "",
    parameters: Mapping[str, str] | None = None,
    width: float | None = None,
    height: float | None = None,
    data: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """One ``members`` value in the graph file the canvas already writes.

    ``type`` is ``samdesk``. A blank nickname is stored as the node name.
    ``position`` defaults to ``[0.0, 0.0]``. Width and height are written into
    ``data`` only when the caller has them; a missing size is what the loader
    already treats as "use the node's default".
    """
    member = member_id_text(member_id)
    node = node_name_text(node_name)
    label = nickname_text(nickname) or node
    place = [0.0, 0.0] if position is None else [
        finite_number(position[0], "position"),
        finite_number(position[1], "position"),
    ]
    extra = _copy_map(data)
    extra["node_name"] = node
    if width is not None:
        extra["width"] = finite_number(width, "width")
    if height is not None:
        extra["height"] = finite_number(height, "height")
    return {
        "member_id": member,
        "type": MEMBER_TYPE,
        "nickname": label,
        "node_name": node,
        "position": place,
        "parameters": strict_parameters(parameters),
        "data": extra,
    }


def connection_record(
    src_member: str,
    src_pin: str,
    dst_member: str,
    dst_pin: str,
    kind: str,
) -> dict[str, Any]:
    """One ``connections`` entry. ``kind`` is stored canonical (``where`` → ``task``)."""
    return {
        "src": {
            "member_id": member_id_text(src_member),
            "name": pin_name(src_pin),
            "role": "out",
        },
        "dst": {
            "member_id": member_id_text(dst_member),
            "name": pin_name(dst_pin),
            "role": "in",
        },
        "kind": canonical_kind(kind),
    }


def seat_connection(
    record: Mapping[str, Any],
    src_pins: Mapping[str, str],
    dst_pins: Mapping[str, str],
) -> dict[str, Any]:
    """Seat both ends on the pins the models declare, and store the live kind.

    ``src_pins`` and ``dst_pins`` map a declared pin name to its kind. An exact
    declared name wins over the seat map. A name the model does not have is
    ``unknown_pin``.
    """
    if not isinstance(record, Mapping):
        raise RunnerProtocolError("connection is not an object")
    src = record.get("src")
    dst = record.get("dst")
    if not isinstance(src, Mapping) or not isinstance(dst, Mapping):
        raise RunnerProtocolError("connection ends are not objects")
    src_name = seat_pin_name(str(src.get("name") or ""), src_pins)
    dst_name = seat_pin_name(str(dst.get("name") or ""), dst_pins)
    if src_name is None or dst_name is None:
        missing = str(src.get("name") or "") if src_name is None else str(dst.get("name") or "")
        raise RunnerProtocolError(f"pin {missing!r} is not declared", code=ERR_UNKNOWN_PIN)
    kind = canonical_kind(str(record.get("kind") or ""))
    if src_pins.get(src_name) != kind or dst_pins.get(dst_name) != kind:
        raise RunnerProtocolError(
            f"cable kind {kind} does not match the pins",
            code=ERR_KIND_MISMATCH,
        )
    return connection_record(
        str(src.get("member_id") or ""),
        src_name,
        str(dst.get("member_id") or ""),
        dst_name,
        kind,
    )


def classify_connect(
    connections: Sequence[Mapping[str, Any]],
    src_member: str,
    src_pin: str,
    dst_member: str,
    dst_pin: str,
) -> str:
    """``added`` or ``present``. A second source on the same input is ``input_taken``.

    Compare the names already stored. Seat the command before calling this.
    The same pair again is ``present`` and is not a second cable.
    """
    src_m = member_id_text(src_member)
    src_p = pin_name(src_pin)
    dst_m = member_id_text(dst_member)
    dst_p = pin_name(dst_pin)
    for item in connections:
        src = item.get("src") if isinstance(item, Mapping) else None
        dst = item.get("dst") if isinstance(item, Mapping) else None
        if not isinstance(src, Mapping) or not isinstance(dst, Mapping):
            continue
        same_input = str(dst.get("member_id") or "") == dst_m and str(dst.get("name") or "") == dst_p
        if not same_input:
            continue
        same_source = str(src.get("member_id") or "") == src_m and str(src.get("name") or "") == src_p
        if same_source:
            return _PRESENT
        raise RunnerProtocolError(
            f"input {dst_m}.{dst_p} already has a cable",
            code=ERR_INPUT_TAKEN,
        )
    return _ADDED


def without_member(document: Mapping[str, Any], member_id: str) -> dict[str, Any]:
    """A graph document with one member, and every cable that touches it, removed.

    Other members and cables are copied. This does not validate the file.
    """
    if not isinstance(document, Mapping):
        raise RunnerProtocolError("graph is not an object")
    member = member_id_text(member_id)
    members = document.get("members")
    connections = document.get("connections", [])
    if not isinstance(members, Mapping):
        raise RunnerProtocolError("members is not an object")
    if not isinstance(connections, Sequence) or isinstance(connections, (str, bytes)):
        raise RunnerProtocolError("connections is not a list")
    kept_members: dict[str, Any] = {}
    for key, value in members.items():
        if str(key) == member:
            continue
        if isinstance(value, Mapping) and str(value.get("member_id") or "") == member:
            continue
        kept_members[str(key)] = dict(value) if isinstance(value, Mapping) else value
    kept_connections: list[Any] = []
    for item in connections:
        if not isinstance(item, Mapping):
            kept_connections.append(item)
            continue
        ends = [item.get("src"), item.get("dst")]
        touched = any(
            isinstance(end, Mapping) and str(end.get("member_id") or "") == member for end in ends
        )
        if touched:
            continue
        copied = dict(item)
        for end_name in ("src", "dst"):
            end = copied.get(end_name)
            if isinstance(end, Mapping):
                copied[end_name] = dict(end)
        kept_connections.append(copied)
    return {"members": kept_members, "connections": kept_connections}


def running_document(graphs: Sequence[str]) -> dict[str, list[str]]:
    """``graphs/RUNNING``: ``{"graphs": ["ark", ...]}``. Stems, no ``.json``."""
    names: list[str] = []
    for item in graphs:
        name = graph_name(item)
        if name not in names:
            names.append(name)
    return {"graphs": names}


def parse_running_document(document: Mapping[str, Any]) -> tuple[str, ...]:
    if not isinstance(document, Mapping):
        raise RunnerProtocolError("RUNNING is not an object")
    raw = document.get("graphs")
    if not isinstance(raw, list):
        raise RunnerProtocolError("RUNNING.graphs is not a list")
    names: list[str] = []
    for item in raw:
        name = graph_name(item)
        if name not in names:
            names.append(name)
    return tuple(names)


def apply_running(graphs: Sequence[str], op: str, graph: str) -> tuple[str, ...]:
    """The running set after one lifecycle op.

    ``start`` appends a stem that is absent. ``stop`` removes it. ``reload``
    leaves the set alone. The file is not created by this function.
    """
    operation = one_of("op", op, LIFECYCLE_OPS)
    name = graph_name(graph)
    current = list(parse_running_document({"graphs": list(graphs)}))
    if operation == "start" and name not in current:
        current.append(name)
    elif operation == "stop":
        current = [item for item in current if item != name]
    return tuple(current)


__all__ = [
    "ActionRequest",
    "BackendRequest",
    "BeginDecision",
    "ControlCommand",
    "DesignCommand",
    "GraphSnapshot",
    "LifecycleCommand",
    "MemberSnapshot",
    "ReplyMemory",
    "RunnerEvent",
    "RunnerFault",
    "RunnerHeartbeat",
    "RunnerReply",
    "address_event_payload",
    "apply_running",
    "classify_connect",
    "connection_record",
    "member_record",
    "parse_running_document",
    "pin_event_payload",
    "running_document",
    "seat_connection",
    "split_state_envelope",
    "state_envelope",
    "state_event_payload",
    "timed_out",
    "without_member",
]
