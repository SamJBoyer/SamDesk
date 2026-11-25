"""Runner Redis messages. Builders and parsers only — no connection.

The layout, who writes each key, and the timeout rules are
``source/contracts/redis/runner.md``. Every stream entry and hash field set
this module emits is a ``dict`` of strings, which is what ``XADD`` and
``HSET`` store. Parsers accept that dict (or the same keys as bytes, for a
client that forgot ``decode_responses``).

Lifecycle commands, design commands, and operator actions are three message
families on three streams. A later restriction on who may write one of them
does not rename the others.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from samdesk_contracts.parameters import parameters_to_json
from samdesk_contracts.runner.cables import VALUE_KINDS, canonical_kind, validate_pin_value
from samdesk_contracts.runner.errors import ProtocolError
from samdesk_contracts.wire.factory import STATUS_QUEUED, STATUS_RUNNING

PROTOCOL_VERSION = "1"

LIFECYCLE_STREAM = "RUNNER:LIFECYCLE"
LIFECYCLE_REPLY_STREAM = "RUNNER:LIFECYCLE:REPLY"
BACKEND_STREAM = "RUNNER:BACKEND"
BACKEND_REPLY_STREAM = "RUNNER:BACKEND:REPLY"

GRAPH_STATE_PREFIX = "RUNNER:GRAPH:"
MEMBER_STATE_PREFIX = "RUNNER:MEMBER:"
HEARTBEAT_PREFIX = "RUNNER:HB:"
CONTROL_PREFIX = "RUNNER:CONTROL:"
DESIGN_PREFIX = "RUNNER:DESIGN:"
ACTION_PREFIX = "RUNNER:ACTION:"
EVENT_PREFIX = "RUNNER:EVENT:"

# Approximate cap for every runner stream, including replies. Same shape as
# the Supervisor control streams. Redis memory only: nothing here is persisted.
RUNNER_STREAM_MAXLEN = 10_000

# Same rhythm as a node back-end (``node_runtime``). A missed key means the
# runner is gone. A Redis error is not a missed key.
RUNNER_HEARTBEAT_INTERVAL_SEC = 5.0
RUNNER_HEARTBEAT_TTL_SEC = 15

DEFAULT_LIFECYCLE_TIMEOUT_MS = 10_000
DEFAULT_BACKEND_TIMEOUT_MS = 10_000
DEFAULT_DESIGN_TIMEOUT_MS = 10_000
DEFAULT_ACTION_TIMEOUT_MS = 30_000
MAX_TIMEOUT_MS = 120_000

# Consumer group on the streams the Supervisor reads. Same name the Supervisor
# already uses for ``SUPERVISOR:LAUNCHREQUEST``. Groups are per stream.
SUPERVISOR_GROUP = "supervisor"
# Consumer group on the streams one graph runner reads.
RUNNER_GROUP = "runner"

# Worktree file, not a graph document. The Supervisor writes it. See runner.md.
RUNNING_SET_FILENAME = "RUNNING"

LIFECYCLE_OPS = frozenset({"start", "stop", "reload"})
BACKEND_OPS = frozenset({"ensure", "release"})
DESIGN_OPS = frozenset(
    {"add_member", "remove_member", "connect", "disconnect", "set_parameters", "save"}
)
HEARTBEAT_STATUSES = frozenset({"running", "reloading", "stopping"})
GRAPH_STATUSES = frozenset(
    {"starting", "running", "reloading", "stopping", "stopped", "error"}
)
EVENT_KINDS = frozenset({"state", "value", "when", "address", "error", "lifecycle"})

ERROR_CODES = frozenset(
    {
        "invalid",
        "not_running",
        "unknown_member",
        "unknown_node",
        "unknown_action",
        "bad_args",
        "incompatible",
        "failed",
        "timeout",
        "redis_down",
    }
)

_GRAPH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MEMBER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ENDPOINT = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,80}$")
_PIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_ACTION = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_CORRELATION = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_TIMESTAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?(Z|[+-]\d{2}:\d{2})$"
)
_LIVE_STATUSES = frozenset({STATUS_QUEUED, STATUS_RUNNING})


def new_correlation_id() -> str:
    """A request id. Callers may pass their own; it must match the same shape."""
    return uuid.uuid4().hex


def require_graph(name: Any) -> str:
    """Graph stem safe to embed in a Redis key. The file suffix is not part of it."""
    text = _text(name).strip()
    if not _GRAPH.match(text):
        raise ProtocolError(f"graph name {name!r} cannot be a runner key")
    return text


def require_member(name: Any) -> str:
    text = _text(name).strip()
    if not _MEMBER.match(text):
        raise ProtocolError(f"member id {name!r} cannot be a runner key")
    return text


def graph_state_key(graph: str) -> str:
    return f"{GRAPH_STATE_PREFIX}{require_graph(graph)}"


def member_state_key(graph: str, member_id: str) -> str:
    return f"{MEMBER_STATE_PREFIX}{require_graph(graph)}:{require_member(member_id)}"


def heartbeat_key(graph: str) -> str:
    return f"{HEARTBEAT_PREFIX}{require_graph(graph)}"


def control_stream(graph: str) -> str:
    return f"{CONTROL_PREFIX}{require_graph(graph)}"


def control_reply_stream(graph: str) -> str:
    return f"{CONTROL_PREFIX}{require_graph(graph)}:REPLY"


def design_stream(graph: str) -> str:
    return f"{DESIGN_PREFIX}{require_graph(graph)}"


def design_reply_stream(graph: str) -> str:
    return f"{DESIGN_PREFIX}{require_graph(graph)}:REPLY"


def action_stream(graph: str) -> str:
    return f"{ACTION_PREFIX}{require_graph(graph)}"


def action_reply_stream(graph: str) -> str:
    return f"{ACTION_PREFIX}{require_graph(graph)}:REPLY"


def event_stream(graph: str) -> str:
    return f"{EVENT_PREFIX}{require_graph(graph)}"


def parse_member_state_key(key: str) -> tuple[str, str]:
    """``(graph, member_id)`` from a member snapshot key."""
    text = _text(key).strip()
    if not text.startswith(MEMBER_STATE_PREFIX):
        raise ProtocolError(f"key {key!r} is not a member snapshot")
    rest = text[len(MEMBER_STATE_PREFIX) :]
    graph, sep, member = rest.partition(":")
    if not sep:
        raise ProtocolError(f"key {key!r} is not a member snapshot")
    return require_graph(graph), require_member(member)


def deadline_ms(now_ms: int, timeout_ms: int) -> int:
    """Absolute deadline on the requester's clock. ``timeout_ms`` is the request's."""
    return _epoch(now_ms) + require_timeout(timeout_ms)


def reply_in_time(deadline: int, now_ms: int) -> bool:
    """True when ``now_ms`` is still within the deadline, inclusive.

    The requester decides. A reply that arrives later is not applied, and the
    requester does not send the request again with the same correlation id.
    """
    return _epoch(now_ms) <= _epoch(deadline)


def require_timeout(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        text = _text(value).strip()
        if not text.isdigit() or (len(text) > 1 and text.startswith("0")):
            raise ProtocolError(f"timeout_ms {value!r} is not a positive integer")
        number = int(text)
    else:
        number = value
    if number < 1 or number > MAX_TIMEOUT_MS:
        raise ProtocolError(
            f"timeout_ms must be 1..{MAX_TIMEOUT_MS} milliseconds, got {number}"
        )
    return number


# --- lifecycle ----------------------------------------------------------------


_LIFECYCLE_FIELDS = frozenset({"v", "op", "graph", "correlation_id", "timeout_ms"})
_LIFECYCLE_REPLY_FIELDS = frozenset(
    {"v", "correlation_id", "ok", "op", "graph", "status", "pid", "reason", "error_code", "error"}
)


@dataclass(frozen=True)
class LifecycleCommand:
    """``start`` / ``stop`` / ``reload`` a graph. The Supervisor consumes these."""

    op: str
    graph: str
    correlation_id: str
    timeout_ms: int

    def __post_init__(self) -> None:
        _set(
            self,
            op=_one_of("lifecycle", "op", self.op, LIFECYCLE_OPS),
            graph=require_graph(self.graph),
            correlation_id=_correlation(self.correlation_id),
            timeout_ms=require_timeout(self.timeout_ms),
        )

    def fields(self) -> dict[str, str]:
        return {
            "v": PROTOCOL_VERSION,
            "op": self.op,
            "graph": self.graph,
            "correlation_id": self.correlation_id,
            "timeout_ms": str(self.timeout_ms),
        }

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> LifecycleCommand:
        raw = _take("lifecycle", fields, _LIFECYCLE_FIELDS)
        _version(raw)
        return cls(
            op=_text(raw["op"]).strip(),
            graph=_text(raw["graph"]),
            correlation_id=_text(raw["correlation_id"]),
            timeout_ms=require_timeout(raw["timeout_ms"]),
        )


def lifecycle_command(
    op: str,
    graph: str,
    *,
    correlation_id: str = "",
    timeout_ms: int = 0,
) -> LifecycleCommand:
    return LifecycleCommand(
        op=op,
        graph=graph,
        correlation_id=correlation_id or new_correlation_id(),
        timeout_ms=timeout_ms or DEFAULT_LIFECYCLE_TIMEOUT_MS,
    )


@dataclass(frozen=True)
class LifecycleReply:
    """One reply on ``RUNNER:LIFECYCLE:REPLY``. The Supervisor is the only writer."""

    correlation_id: str
    ok: bool
    op: str
    graph: str
    status: str
    pid: str = ""
    reason: str = ""
    error_code: str = ""
    error: str = ""

    def __post_init__(self) -> None:
        op = _one_of("lifecycle reply", "op", self.op, LIFECYCLE_OPS)
        status = _text(self.status).strip()
        reason = _text(self.reason).strip()
        ok = self.ok if isinstance(self.ok, bool) else _bool("lifecycle reply", self.ok)
        _outcome(ok, self.error_code, self.error)
        _check_lifecycle_status(op, ok, status, reason)
        _set(
            self,
            correlation_id=_correlation(self.correlation_id),
            ok=ok,
            op=op,
            graph=require_graph(self.graph),
            status=status,
            pid=_pid(self.pid, allow_empty=status in {"rejected", "stopped"}),
            reason=reason,
            error_code=_text(self.error_code).strip(),
            error=_text(self.error).strip(),
        )

    def fields(self) -> dict[str, str]:
        return {
            "v": PROTOCOL_VERSION,
            "correlation_id": self.correlation_id,
            "ok": _bool_text(self.ok),
            "op": self.op,
            "graph": self.graph,
            "status": self.status,
            "pid": self.pid,
            "reason": self.reason,
            "error_code": self.error_code,
            "error": self.error,
        }

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> LifecycleReply:
        raw = _take("lifecycle reply", fields, _LIFECYCLE_REPLY_FIELDS)
        _version(raw)
        return cls(
            correlation_id=_text(raw["correlation_id"]),
            ok=_bool("lifecycle reply", raw["ok"]),
            op=_text(raw["op"]).strip(),
            graph=_text(raw["graph"]),
            status=_text(raw["status"]).strip(),
            pid=_text(raw["pid"]).strip(),
            reason=_text(raw["reason"]).strip(),
            error_code=_text(raw["error_code"]).strip(),
            error=_text(raw["error"]).strip(),
        )


def _check_lifecycle_status(op: str, ok: bool, status: str, reason: str) -> None:
    if not ok:
        if status != "rejected":
            raise ProtocolError("a failed lifecycle reply has status rejected")
        if reason:
            raise ProtocolError("a failed lifecycle reply has an empty reason")
        return
    expected = {"start": {"started", "already_running"}, "stop": {"stopped"}, "reload": {"reloaded"}}
    if status not in expected[op]:
        raise ProtocolError(f"lifecycle {op} reply status {status!r} does not match")
    if op == "stop" and reason not in {"", "already_stopped"}:
        raise ProtocolError(f"lifecycle stop reason {reason!r} is not allowed")
    if op == "start" and status == "started" and reason:
        raise ProtocolError("a started lifecycle reply has an empty reason")
    if op == "start" and status == "already_running" and reason != "already_running":
        raise ProtocolError("already_running needs reason already_running")
    if op == "reload" and reason:
        raise ProtocolError("a reloaded lifecycle reply has an empty reason")


# --- control (Supervisor → the running graph) --------------------------------


_CONTROL_FIELDS = _LIFECYCLE_FIELDS
_CONTROL_REPLY_FIELDS = frozenset(
    {"v", "correlation_id", "ok", "op", "graph", "status", "error_code", "error"}
)


@dataclass(frozen=True)
class ControlCommand:
    """``reload`` forwarded to the runner. The runner does not read lifecycle."""

    op: str
    graph: str
    correlation_id: str
    timeout_ms: int

    def __post_init__(self) -> None:
        op = _one_of("control", "op", self.op, frozenset({"reload"}))
        _set(
            self,
            op=op,
            graph=require_graph(self.graph),
            correlation_id=_correlation(self.correlation_id),
            timeout_ms=require_timeout(self.timeout_ms),
        )

    def fields(self) -> dict[str, str]:
        return {
            "v": PROTOCOL_VERSION,
            "op": self.op,
            "graph": self.graph,
            "correlation_id": self.correlation_id,
            "timeout_ms": str(self.timeout_ms),
        }

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> ControlCommand:
        raw = _take("control", fields, _CONTROL_FIELDS)
        _version(raw)
        return cls(
            op=_text(raw["op"]).strip(),
            graph=_text(raw["graph"]),
            correlation_id=_text(raw["correlation_id"]),
            timeout_ms=require_timeout(raw["timeout_ms"]),
        )


def control_command(
    graph: str,
    *,
    correlation_id: str = "",
    timeout_ms: int = 0,
) -> ControlCommand:
    return ControlCommand(
        op="reload",
        graph=graph,
        correlation_id=correlation_id or new_correlation_id(),
        timeout_ms=timeout_ms or DEFAULT_LIFECYCLE_TIMEOUT_MS,
    )


@dataclass(frozen=True)
class ControlReply:
    correlation_id: str
    ok: bool
    graph: str
    status: str
    error_code: str = ""
    error: str = ""
    op: str = "reload"

    def __post_init__(self) -> None:
        ok = self.ok if isinstance(self.ok, bool) else _bool("control reply", self.ok)
        status = _text(self.status).strip()
        _outcome(ok, self.error_code, self.error)
        if ok and status != "reloaded":
            raise ProtocolError("a successful control reply has status reloaded")
        if not ok and status != "rejected":
            raise ProtocolError("a failed control reply has status rejected")
        _set(
            self,
            correlation_id=_correlation(self.correlation_id),
            ok=ok,
            graph=require_graph(self.graph),
            status=status,
            error_code=_text(self.error_code).strip(),
            error=_text(self.error).strip(),
            op=_one_of("control reply", "op", self.op, frozenset({"reload"})),
        )

    def fields(self) -> dict[str, str]:
        return {
            "v": PROTOCOL_VERSION,
            "correlation_id": self.correlation_id,
            "ok": _bool_text(self.ok),
            "op": self.op,
            "graph": self.graph,
            "status": self.status,
            "error_code": self.error_code,
            "error": self.error,
        }

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> ControlReply:
        raw = _take("control reply", fields, _CONTROL_REPLY_FIELDS)
        _version(raw)
        return cls(
            correlation_id=_text(raw["correlation_id"]),
            ok=_bool("control reply", raw["ok"]),
            graph=_text(raw["graph"]),
            status=_text(raw["status"]).strip(),
            error_code=_text(raw["error_code"]).strip(),
            error=_text(raw["error"]).strip(),
            op=_text(raw["op"]).strip(),
        )


# --- back-end requests (runner → Supervisor) ---------------------------------


_BACKEND_FIELDS = frozenset(
    {
        "v",
        "op",
        "graph",
        "member_id",
        "node_endpoint",
        "parameters",
        "factory",
        "correlation_id",
        "timeout_ms",
    }
)
_BACKEND_REPLY_FIELDS = frozenset(
    {
        "v",
        "correlation_id",
        "ok",
        "op",
        "graph",
        "member_id",
        "node_endpoint",
        "unique_id",
        "status",
        "reason",
        "error_code",
        "error",
    }
)


@dataclass(frozen=True)
class BackendCommand:
    """Ask the Supervisor to launch or drop one member back-end.

    The runner never writes ``SUPERVISOR:LAUNCHREQUEST``. ``parameters`` uses
    that stream's convention: ``""`` or a JSON object of strings. The
    Supervisor adds ``MEMBER_ID`` from ``member_id`` when it builds the
    process environment. ``factory`` is true when this back-end writes
    ``CLOUDRUN`` or ``REMOTERUN``.
    """

    op: str
    graph: str
    member_id: str
    node_endpoint: str
    parameters: Mapping[str, str]
    factory: bool
    correlation_id: str
    timeout_ms: int

    def __post_init__(self) -> None:
        params = _parameter_map(self.parameters)
        _set(
            self,
            op=_one_of("backend", "op", self.op, BACKEND_OPS),
            graph=require_graph(self.graph),
            member_id=require_member(self.member_id),
            node_endpoint=_endpoint(self.node_endpoint),
            parameters=params,
            factory=self.factory if isinstance(self.factory, bool) else _bool("backend", self.factory),
            correlation_id=_correlation(self.correlation_id),
            timeout_ms=require_timeout(self.timeout_ms),
        )

    def fields(self) -> dict[str, str]:
        return {
            "v": PROTOCOL_VERSION,
            "op": self.op,
            "graph": self.graph,
            "member_id": self.member_id,
            "node_endpoint": self.node_endpoint,
            "parameters": parameters_to_json(self.parameters),
            "factory": _bool_text(self.factory),
            "correlation_id": self.correlation_id,
            "timeout_ms": str(self.timeout_ms),
        }

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> BackendCommand:
        raw = _take("backend", fields, _BACKEND_FIELDS)
        _version(raw)
        return cls(
            op=_text(raw["op"]).strip(),
            graph=_text(raw["graph"]),
            member_id=_text(raw["member_id"]),
            node_endpoint=_text(raw["node_endpoint"]),
            parameters=_parse_parameters(raw["parameters"]),
            factory=_bool("backend", raw["factory"]),
            correlation_id=_text(raw["correlation_id"]),
            timeout_ms=require_timeout(raw["timeout_ms"]),
        )


def backend_command(
    op: str,
    graph: str,
    member_id: str,
    node_endpoint: str,
    *,
    parameters: Mapping[str, Any] | None = None,
    factory: bool = False,
    correlation_id: str = "",
    timeout_ms: int = 0,
) -> BackendCommand:
    return BackendCommand(
        op=op,
        graph=graph,
        member_id=member_id,
        node_endpoint=node_endpoint,
        parameters=_parameter_map(parameters or {}),
        factory=factory,
        correlation_id=correlation_id or new_correlation_id(),
        timeout_ms=timeout_ms or DEFAULT_BACKEND_TIMEOUT_MS,
    )


@dataclass(frozen=True)
class BackendReply:
    correlation_id: str
    ok: bool
    op: str
    graph: str
    member_id: str
    node_endpoint: str
    status: str
    unique_id: str = ""
    reason: str = ""
    error_code: str = ""
    error: str = ""

    def __post_init__(self) -> None:
        ok = self.ok if isinstance(self.ok, bool) else _bool("backend reply", self.ok)
        op = _one_of("backend reply", "op", self.op, BACKEND_OPS)
        status = _text(self.status).strip()
        reason = _text(self.reason).strip()
        _outcome(ok, self.error_code, self.error)
        _check_backend_status(op, ok, status, reason)
        unique = _text(self.unique_id).strip()
        if status in {"running", "kept"} and not _MEMBER.match(unique):
            raise ProtocolError("a running or kept back-end reply needs unique_id")
        if unique and not _MEMBER.match(unique):
            raise ProtocolError(f"unique_id {unique!r} cannot be a runner key")
        _set(
            self,
            correlation_id=_correlation(self.correlation_id),
            ok=ok,
            op=op,
            graph=require_graph(self.graph),
            member_id=require_member(self.member_id),
            node_endpoint=_endpoint(self.node_endpoint),
            status=status,
            unique_id=unique,
            reason=reason,
            error_code=_text(self.error_code).strip(),
            error=_text(self.error).strip(),
        )

    def fields(self) -> dict[str, str]:
        return {
            "v": PROTOCOL_VERSION,
            "correlation_id": self.correlation_id,
            "ok": _bool_text(self.ok),
            "op": self.op,
            "graph": self.graph,
            "member_id": self.member_id,
            "node_endpoint": self.node_endpoint,
            "unique_id": self.unique_id,
            "status": self.status,
            "reason": self.reason,
            "error_code": self.error_code,
            "error": self.error,
        }

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> BackendReply:
        raw = _take("backend reply", fields, _BACKEND_REPLY_FIELDS)
        _version(raw)
        return cls(
            correlation_id=_text(raw["correlation_id"]),
            ok=_bool("backend reply", raw["ok"]),
            op=_text(raw["op"]).strip(),
            graph=_text(raw["graph"]),
            member_id=_text(raw["member_id"]),
            node_endpoint=_text(raw["node_endpoint"]),
            status=_text(raw["status"]).strip(),
            unique_id=_text(raw["unique_id"]).strip(),
            reason=_text(raw["reason"]).strip(),
            error_code=_text(raw["error_code"]).strip(),
            error=_text(raw["error"]).strip(),
        )


def _check_backend_status(op: str, ok: bool, status: str, reason: str) -> None:
    if not ok:
        if status != "rejected" or reason:
            raise ProtocolError("a failed backend reply has status rejected and an empty reason")
        return
    if op == "ensure" and status == "running" and reason not in {"", "replaced"}:
        raise ProtocolError(f"ensure running reason {reason!r} is not allowed")
    elif op == "ensure" and status == "kept" and reason not in {"parameters_match", "unsettled"}:
        raise ProtocolError(f"ensure kept reason {reason!r} is not allowed")
    elif op == "release" and status == "released" and reason not in {"", "already_stopped"}:
        raise ProtocolError(f"release reason {reason!r} is not allowed")
    elif op == "release" and status == "kept" and reason != "unsettled":
        raise ProtocolError("a kept release has reason unsettled")
    elif status not in {"running", "kept", "released"}:
        raise ProtocolError(f"backend reply status {status!r} is not allowed")
    if op == "ensure" and status == "released":
        raise ProtocolError("ensure does not reply released")
    if op == "release" and status == "running":
        raise ProtocolError("release does not reply running")


# --- actions (operator → runner) ---------------------------------------------


_ACTION_FIELDS = frozenset(
    {"v", "correlation_id", "timeout_ms", "graph", "member_id", "action", "args"}
)
_ACTION_REPLY_FIELDS = frozenset(
    {
        "v",
        "correlation_id",
        "ok",
        "graph",
        "member_id",
        "action",
        "result",
        "error_code",
        "error",
    }
)


@dataclass(frozen=True)
class ActionCommand:
    """One public call on a member. Not a design command and not lifecycle."""

    graph: str
    member_id: str
    action: str
    args: Mapping[str, Any]
    correlation_id: str
    timeout_ms: int

    def __post_init__(self) -> None:
        _set(
            self,
            graph=require_graph(self.graph),
            member_id=require_member(self.member_id),
            action=_action_name(self.action),
            args=_json_object(self.args, "action args"),
            correlation_id=_correlation(self.correlation_id),
            timeout_ms=require_timeout(self.timeout_ms),
        )

    def fields(self) -> dict[str, str]:
        return {
            "v": PROTOCOL_VERSION,
            "correlation_id": self.correlation_id,
            "timeout_ms": str(self.timeout_ms),
            "graph": self.graph,
            "member_id": self.member_id,
            "action": self.action,
            "args": _dump(self.args),
        }

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> ActionCommand:
        raw = _take("action", fields, _ACTION_FIELDS)
        _version(raw)
        return cls(
            graph=_text(raw["graph"]),
            member_id=_text(raw["member_id"]),
            action=_text(raw["action"]),
            args=_load_object(raw["args"], "action args"),
            correlation_id=_text(raw["correlation_id"]),
            timeout_ms=require_timeout(raw["timeout_ms"]),
        )


def action_command(
    graph: str,
    member_id: str,
    action: str,
    args: Mapping[str, Any] | None = None,
    *,
    correlation_id: str = "",
    timeout_ms: int = 0,
) -> ActionCommand:
    return ActionCommand(
        graph=graph,
        member_id=member_id,
        action=action,
        args=dict(args or {}),
        correlation_id=correlation_id or new_correlation_id(),
        timeout_ms=timeout_ms or DEFAULT_ACTION_TIMEOUT_MS,
    )


@dataclass(frozen=True)
class ActionReply:
    correlation_id: str
    ok: bool
    graph: str
    member_id: str
    action: str
    result: Any = None
    error_code: str = ""
    error: str = ""

    def __post_init__(self) -> None:
        ok = self.ok if isinstance(self.ok, bool) else _bool("action reply", self.ok)
        _outcome(ok, self.error_code, self.error)
        result = _json_copy(self.result, "action result")
        if not ok and result is not None:
            raise ProtocolError("a failed action reply has result null")
        _set(
            self,
            correlation_id=_correlation(self.correlation_id),
            ok=ok,
            graph=require_graph(self.graph),
            member_id=require_member(self.member_id),
            action=_action_name(self.action),
            result=result,
            error_code=_text(self.error_code).strip(),
            error=_text(self.error).strip(),
        )

    def fields(self) -> dict[str, str]:
        return {
            "v": PROTOCOL_VERSION,
            "correlation_id": self.correlation_id,
            "ok": _bool_text(self.ok),
            "graph": self.graph,
            "member_id": self.member_id,
            "action": self.action,
            "result": _dump(self.result),
            "error_code": self.error_code,
            "error": self.error,
        }

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> ActionReply:
        raw = _take("action reply", fields, _ACTION_REPLY_FIELDS)
        _version(raw)
        return cls(
            correlation_id=_text(raw["correlation_id"]),
            ok=_bool("action reply", raw["ok"]),
            graph=_text(raw["graph"]),
            member_id=_text(raw["member_id"]),
            action=_text(raw["action"]),
            result=_load_json(raw["result"], "action result"),
            error_code=_text(raw["error_code"]).strip(),
            error=_text(raw["error"]).strip(),
        )


# --- design (human edits → runner) -------------------------------------------


_DESIGN_COMMON = frozenset({"v", "op", "graph", "correlation_id", "timeout_ms"})
_DESIGN_BY_OP = {
    "add_member": _DESIGN_COMMON
    | {"member_id", "node_name", "nickname", "position", "parameters", "data"},
    "remove_member": _DESIGN_COMMON | {"member_id"},
    "connect": _DESIGN_COMMON | {"src_member", "src_pin", "dst_member", "dst_pin", "kind"},
    "disconnect": _DESIGN_COMMON | {"src_member", "src_pin", "dst_member", "dst_pin"},
    "set_parameters": _DESIGN_COMMON | {"member_id", "parameters"},
    "save": _DESIGN_COMMON,
}
_DESIGN_REPLY_FIELDS = frozenset(
    {"v", "correlation_id", "ok", "op", "graph", "member_id", "error_code", "error"}
)


@dataclass(frozen=True)
class DesignCommand:
    """An edit to the graph document. Applied live, then saved in the existing JSON shape.

    ``member_id`` may be empty on ``add_member``; the runner assigns one and
    echoes it on the reply. A legacy ``kind`` is stored as its live kind.
    Pin names are not rewritten here — the runner seats them against the model.
    """

    op: str
    graph: str
    correlation_id: str
    timeout_ms: int
    member_id: str = ""
    node_name: str = ""
    nickname: str = ""
    position: tuple[float, float] = ()
    parameters: Mapping[str, str] = None  # type: ignore[assignment]
    data: Mapping[str, Any] = None  # type: ignore[assignment]
    src_member: str = ""
    src_pin: str = ""
    dst_member: str = ""
    dst_pin: str = ""
    kind: str = ""

    def __post_init__(self) -> None:
        op = _one_of("design", "op", self.op, DESIGN_OPS)
        params = _parameter_map({} if self.parameters is None else self.parameters)
        data = _data_map({} if self.data is None else self.data)
        position = _position(self.position, required=op == "add_member")
        member = _text(self.member_id).strip()
        node_name = _text(self.node_name).strip()
        nickname = _text(self.nickname).strip()
        if op == "add_member":
            if member:
                member = require_member(member)
            node_name = _endpoint(node_name)
            if not nickname:
                nickname = node_name
        elif op in {"remove_member", "set_parameters"}:
            member = require_member(member)
        src_member = _text(self.src_member).strip()
        dst_member = _text(self.dst_member).strip()
        src_pin = _text(self.src_pin).strip()
        dst_pin = _text(self.dst_pin).strip()
        kind = _text(self.kind).strip()
        if op in {"connect", "disconnect"}:
            src_member = require_member(src_member)
            dst_member = require_member(dst_member)
            src_pin = _pin_name(src_pin)
            dst_pin = _pin_name(dst_pin)
        if op == "connect":
            kind = canonical_kind(kind)
        _set(
            self,
            op=op,
            graph=require_graph(self.graph),
            correlation_id=_correlation(self.correlation_id),
            timeout_ms=require_timeout(self.timeout_ms),
            member_id=member,
            node_name=node_name,
            nickname=nickname,
            position=position,
            parameters=params,
            data=data,
            src_member=src_member,
            src_pin=src_pin,
            dst_member=dst_member,
            dst_pin=dst_pin,
            kind=kind,
        )

    def fields(self) -> dict[str, str]:
        out = {
            "v": PROTOCOL_VERSION,
            "op": self.op,
            "graph": self.graph,
            "correlation_id": self.correlation_id,
            "timeout_ms": str(self.timeout_ms),
        }
        if self.op == "add_member":
            out.update(
                {
                    "member_id": self.member_id,
                    "node_name": self.node_name,
                    "nickname": self.nickname,
                    "position": _dump(list(self.position)),
                    "parameters": _dump(dict(self.parameters)),
                    "data": _dump(dict(self.data)),
                }
            )
        elif self.op == "remove_member":
            out["member_id"] = self.member_id
        elif self.op == "connect":
            out.update(
                {
                    "src_member": self.src_member,
                    "src_pin": self.src_pin,
                    "dst_member": self.dst_member,
                    "dst_pin": self.dst_pin,
                    "kind": self.kind,
                }
            )
        elif self.op == "disconnect":
            out.update(
                {
                    "src_member": self.src_member,
                    "src_pin": self.src_pin,
                    "dst_member": self.dst_member,
                    "dst_pin": self.dst_pin,
                }
            )
        elif self.op == "set_parameters":
            out["member_id"] = self.member_id
            out["parameters"] = _dump(dict(self.parameters))
        return out

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> DesignCommand:
        if not isinstance(fields, Mapping):
            raise ProtocolError("design fields must be a mapping")
        fields = _decode_keys(fields)
        if "op" not in fields:
            raise ProtocolError("design requires op")
        op = _text(fields.get("op")).strip()
        if op not in _DESIGN_BY_OP:
            raise ProtocolError(f"design op {op!r} is not one of {', '.join(sorted(DESIGN_OPS))}")
        raw = _take("design", fields, _DESIGN_BY_OP[op])
        _version(raw)
        position: tuple[float, float] | tuple[()] = ()
        if op == "add_member":
            loaded = _load_json(raw["position"], "position")
            position = _position(loaded, required=True)
        parameters = _parse_parameters(raw["parameters"]) if "parameters" in raw else {}
        data = _data_map(_load_object(raw["data"], "data")) if "data" in raw else {}
        return cls(
            op=op,
            graph=_text(raw["graph"]),
            correlation_id=_text(raw["correlation_id"]),
            timeout_ms=require_timeout(raw["timeout_ms"]),
            member_id=_text(raw.get("member_id", "")),
            node_name=_text(raw.get("node_name", "")),
            nickname=_text(raw.get("nickname", "")),
            position=position,
            parameters=parameters,
            data=data,
            src_member=_text(raw.get("src_member", "")),
            src_pin=_text(raw.get("src_pin", "")),
            dst_member=_text(raw.get("dst_member", "")),
            dst_pin=_text(raw.get("dst_pin", "")),
            kind=_text(raw.get("kind", "")),
        )


def _design(
    op: str,
    graph: str,
    *,
    correlation_id: str,
    timeout_ms: int,
    **kwargs: Any,
) -> DesignCommand:
    return DesignCommand(
        op=op,
        graph=graph,
        correlation_id=correlation_id or new_correlation_id(),
        timeout_ms=timeout_ms or DEFAULT_DESIGN_TIMEOUT_MS,
        **kwargs,
    )


def add_member_command(
    graph: str,
    node_name: str,
    position: Sequence[float],
    *,
    member_id: str = "",
    nickname: str = "",
    parameters: Mapping[str, Any] | None = None,
    data: Mapping[str, Any] | None = None,
    correlation_id: str = "",
    timeout_ms: int = 0,
) -> DesignCommand:
    return _design(
        "add_member",
        graph,
        correlation_id=correlation_id,
        timeout_ms=timeout_ms,
        member_id=member_id,
        node_name=node_name,
        nickname=nickname,
        position=tuple(position),
        parameters=parameters or {},
        data=data or {},
    )


def remove_member_command(
    graph: str,
    member_id: str,
    *,
    correlation_id: str = "",
    timeout_ms: int = 0,
) -> DesignCommand:
    return _design(
        "remove_member",
        graph,
        correlation_id=correlation_id,
        timeout_ms=timeout_ms,
        member_id=member_id,
    )


def connect_command(
    graph: str,
    *,
    src_member: str,
    src_pin: str,
    dst_member: str,
    dst_pin: str,
    kind: str,
    correlation_id: str = "",
    timeout_ms: int = 0,
) -> DesignCommand:
    return _design(
        "connect",
        graph,
        correlation_id=correlation_id,
        timeout_ms=timeout_ms,
        src_member=src_member,
        src_pin=src_pin,
        dst_member=dst_member,
        dst_pin=dst_pin,
        kind=kind,
    )


def disconnect_command(
    graph: str,
    *,
    src_member: str,
    src_pin: str,
    dst_member: str,
    dst_pin: str,
    correlation_id: str = "",
    timeout_ms: int = 0,
) -> DesignCommand:
    return _design(
        "disconnect",
        graph,
        correlation_id=correlation_id,
        timeout_ms=timeout_ms,
        src_member=src_member,
        src_pin=src_pin,
        dst_member=dst_member,
        dst_pin=dst_pin,
    )


def set_parameters_command(
    graph: str,
    member_id: str,
    parameters: Mapping[str, Any],
    *,
    correlation_id: str = "",
    timeout_ms: int = 0,
) -> DesignCommand:
    return _design(
        "set_parameters",
        graph,
        correlation_id=correlation_id,
        timeout_ms=timeout_ms,
        member_id=member_id,
        parameters=parameters,
    )


def save_command(
    graph: str,
    *,
    correlation_id: str = "",
    timeout_ms: int = 0,
) -> DesignCommand:
    return _design("save", graph, correlation_id=correlation_id, timeout_ms=timeout_ms)


@dataclass(frozen=True)
class DesignReply:
    correlation_id: str
    ok: bool
    op: str
    graph: str
    member_id: str = ""
    error_code: str = ""
    error: str = ""

    def __post_init__(self) -> None:
        ok = self.ok if isinstance(self.ok, bool) else _bool("design reply", self.ok)
        op = _one_of("design reply", "op", self.op, DESIGN_OPS)
        member = _text(self.member_id).strip()
        if member:
            member = require_member(member)
        if ok and op == "add_member" and not member:
            raise ProtocolError("add_member replies with the stored member id")
        _outcome(ok, self.error_code, self.error)
        _set(
            self,
            correlation_id=_correlation(self.correlation_id),
            ok=ok,
            op=op,
            graph=require_graph(self.graph),
            member_id=member,
            error_code=_text(self.error_code).strip(),
            error=_text(self.error).strip(),
        )

    def fields(self) -> dict[str, str]:
        return {
            "v": PROTOCOL_VERSION,
            "correlation_id": self.correlation_id,
            "ok": _bool_text(self.ok),
            "op": self.op,
            "graph": self.graph,
            "member_id": self.member_id,
            "error_code": self.error_code,
            "error": self.error,
        }

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> DesignReply:
        raw = _take("design reply", fields, _DESIGN_REPLY_FIELDS)
        _version(raw)
        return cls(
            correlation_id=_text(raw["correlation_id"]),
            ok=_bool("design reply", raw["ok"]),
            op=_text(raw["op"]).strip(),
            graph=_text(raw["graph"]),
            member_id=_text(raw["member_id"]).strip(),
            error_code=_text(raw["error_code"]).strip(),
            error=_text(raw["error"]).strip(),
        )


# --- state, heartbeat, events ------------------------------------------------


_GRAPH_FIELDS = frozenset(
    {"v", "graph", "status", "pid", "started_at", "updated_at", "member_ids", "error"}
)
_MEMBER_FIELDS = frozenset(
    {
        "v",
        "graph",
        "member_id",
        "node_name",
        "nickname",
        "updated_at",
        "state",
        "parameters",
        "error",
        "settled",
    }
)
_HEARTBEAT_FIELDS = frozenset({"v", "graph", "pid", "status", "beat_at"})
_EVENT_FIELDS = frozenset(
    {"v", "graph", "member_id", "kind", "pin", "payload", "ts", "seq", "correlation_id"}
)


@dataclass(frozen=True)
class GraphSnapshot:
    """``RUNNER:GRAPH:<graph>``. The current picture of one runner."""

    graph: str
    status: str
    started_at: str
    updated_at: str
    member_ids: tuple[str, ...]
    pid: str = ""
    error: str = ""

    def __post_init__(self) -> None:
        status = _one_of("graph", "status", self.status, GRAPH_STATUSES)
        error = _text(self.error).strip()
        if status == "error" and not error:
            raise ProtocolError("a graph in error needs an error message")
        if status != "error" and error:
            raise ProtocolError("graph error is empty unless status is error")
        ids: list[str] = []
        for member in self.member_ids:
            text = require_member(member)
            if text in ids:
                raise ProtocolError(f"member {text} is listed twice")
            ids.append(text)
        _set(
            self,
            graph=require_graph(self.graph),
            status=status,
            started_at=_timestamp(self.started_at),
            updated_at=_timestamp(self.updated_at),
            member_ids=tuple(ids),
            pid=_pid(self.pid, allow_empty=status in {"starting", "stopped", "error"}),
            error=error,
        )

    def fields(self) -> dict[str, str]:
        return {
            "v": PROTOCOL_VERSION,
            "graph": self.graph,
            "status": self.status,
            "pid": self.pid,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "member_ids": _dump(list(self.member_ids)),
            "error": self.error,
        }

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> GraphSnapshot:
        raw = _take("graph", fields, _GRAPH_FIELDS)
        _version(raw)
        loaded = _load_json(raw["member_ids"], "member_ids")
        if not isinstance(loaded, list) or not all(isinstance(item, str) for item in loaded):
            raise ProtocolError("member_ids must be a JSON array of strings")
        return cls(
            graph=_text(raw["graph"]),
            status=_text(raw["status"]).strip(),
            started_at=_text(raw["started_at"]),
            updated_at=_text(raw["updated_at"]),
            member_ids=tuple(loaded),
            pid=_text(raw["pid"]).strip(),
            error=_text(raw["error"]).strip(),
        )


@dataclass(frozen=True)
class MemberSnapshot:
    """``RUNNER:MEMBER:<graph>:<member>``. ``state`` is what a view renders."""

    graph: str
    member_id: str
    node_name: str
    nickname: str
    updated_at: str
    state: Mapping[str, Any]
    parameters: Mapping[str, str]
    error: str = ""
    settled: bool = True

    def __post_init__(self) -> None:
        state = _json_object(self.state, "member state")
        _set(
            self,
            graph=require_graph(self.graph),
            member_id=require_member(self.member_id),
            node_name=_endpoint(self.node_name),
            nickname=_text(self.nickname).strip(),
            updated_at=_timestamp(self.updated_at),
            state=state,
            parameters=_parameter_map(self.parameters),
            error=_text(self.error).strip(),
            settled=self.settled if isinstance(self.settled, bool) else _bool("member", self.settled),
        )

    def fields(self) -> dict[str, str]:
        return {
            "v": PROTOCOL_VERSION,
            "graph": self.graph,
            "member_id": self.member_id,
            "node_name": self.node_name,
            "nickname": self.nickname,
            "updated_at": self.updated_at,
            "state": _dump(dict(self.state)),
            "parameters": _dump(dict(self.parameters)),
            "error": self.error,
            "settled": _bool_text(self.settled),
        }

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> MemberSnapshot:
        raw = _take("member", fields, _MEMBER_FIELDS)
        _version(raw)
        return cls(
            graph=_text(raw["graph"]),
            member_id=_text(raw["member_id"]),
            node_name=_text(raw["node_name"]),
            nickname=_text(raw["nickname"]).strip(),
            updated_at=_text(raw["updated_at"]),
            state=_load_object(raw["state"], "member state"),
            parameters=_parse_parameters_object(_load_object(raw["parameters"], "parameters")),
            error=_text(raw["error"]).strip(),
            settled=_bool("member", raw["settled"]),
        )


@dataclass(frozen=True)
class Heartbeat:
    """``RUNNER:HB:<graph>``, refreshed every interval and expired after the TTL."""

    graph: str
    pid: str
    status: str
    beat_at: str

    def __post_init__(self) -> None:
        _set(
            self,
            graph=require_graph(self.graph),
            pid=_pid(self.pid, allow_empty=False),
            status=_one_of("heartbeat", "status", self.status, HEARTBEAT_STATUSES),
            beat_at=_timestamp(self.beat_at),
        )

    def fields(self) -> dict[str, str]:
        return {
            "v": PROTOCOL_VERSION,
            "graph": self.graph,
            "pid": self.pid,
            "status": self.status,
            "beat_at": self.beat_at,
        }

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> Heartbeat:
        raw = _take("heartbeat", fields, _HEARTBEAT_FIELDS)
        _version(raw)
        return cls(
            graph=_text(raw["graph"]),
            pid=_text(raw["pid"]).strip(),
            status=_text(raw["status"]).strip(),
            beat_at=_text(raw["beat_at"]),
        )


@dataclass(frozen=True)
class RunnerEvent:
    """One entry on ``RUNNER:EVENT:<graph>``. The hash is the picture; this is the wake-up."""

    graph: str
    kind: str
    ts: str
    seq: int
    member_id: str = ""
    pin: str = ""
    payload: Mapping[str, Any] = None  # type: ignore[assignment]
    correlation_id: str = ""

    def __post_init__(self) -> None:
        kind = _one_of("event", "kind", self.kind, EVENT_KINDS)
        member = _text(self.member_id).strip()
        if member:
            member = require_member(member)
        pin = _text(self.pin).strip()
        if pin:
            pin = _pin_name(pin)
        payload = _json_object({} if self.payload is None else self.payload, "event payload")
        correlation = _text(self.correlation_id).strip()
        if correlation:
            correlation = _correlation(correlation)
        _check_event(kind, member, pin, payload)
        seq = self.seq
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
            raise ProtocolError(f"event seq {seq!r} is not a non-negative integer")
        _set(
            self,
            graph=require_graph(self.graph),
            kind=kind,
            ts=_timestamp(self.ts),
            seq=seq,
            member_id=member,
            pin=pin,
            payload=payload,
            correlation_id=correlation,
        )

    def fields(self) -> dict[str, str]:
        return {
            "v": PROTOCOL_VERSION,
            "graph": self.graph,
            "member_id": self.member_id,
            "kind": self.kind,
            "pin": self.pin,
            "payload": _dump(dict(self.payload)),
            "ts": self.ts,
            "seq": str(self.seq),
            "correlation_id": self.correlation_id,
        }

    @classmethod
    def parse(cls, fields: Mapping[str, Any]) -> RunnerEvent:
        raw = _take("event", fields, _EVENT_FIELDS)
        _version(raw)
        seq_text = _text(raw["seq"]).strip()
        if not seq_text.isdigit():
            raise ProtocolError(f"event seq {raw['seq']!r} is not a non-negative integer")
        return cls(
            graph=_text(raw["graph"]),
            kind=_text(raw["kind"]).strip(),
            ts=_text(raw["ts"]),
            seq=int(seq_text),
            member_id=_text(raw["member_id"]).strip(),
            pin=_text(raw["pin"]).strip(),
            payload=_load_object(raw["payload"], "event payload"),
            correlation_id=_text(raw["correlation_id"]).strip(),
        )


def _exact_keys(payload: Mapping[str, Any], keys: tuple[str, ...], what: str) -> None:
    if set(payload) != set(keys):
        wanted = ", ".join(keys) if keys else "no fields"
        raise ProtocolError(f"{what} payload must have {wanted}")


def _check_event(kind: str, member: str, pin: str, payload: Mapping[str, Any]) -> None:
    if kind in {"value", "when", "address"}:
        if not member:
            raise ProtocolError(f"event {kind} requires a member_id")
        if not pin:
            raise ProtocolError(f"event {kind} requires a pin")
    elif pin:
        raise ProtocolError(f"event {kind} has no pin")
    if kind == "when":
        _exact_keys(payload, (), "when event")
    elif kind == "state":
        if member:
            _exact_keys(payload, (), "state event")
        elif set(payload) == {"status"}:
            _one_of("event", "status", str(payload.get("status") or ""), GRAPH_STATUSES)
        elif payload:
            raise ProtocolError("a graph state event payload is {} or {status}")
    elif kind == "value":
        _exact_keys(payload, ("kind", "value"), "value event")
        raw_kind = str(payload.get("kind") or "").strip()
        live = canonical_kind(raw_kind)
        if live != raw_kind or live not in VALUE_KINDS:
            raise ProtocolError(f"value event kind {raw_kind!r} is not a value kind")
        validate_pin_value(live, payload.get("value"))
    elif kind == "address":
        _exact_keys(payload, ("order_id", "input_id"), "address event")
        order = payload.get("order_id")
        target = payload.get("input_id")
        if not isinstance(order, str) or not order.strip():
            raise ProtocolError("an address event needs order_id")
        if not isinstance(target, str) or not target.strip():
            raise ProtocolError("an address event needs input_id")
    elif kind == "error":
        _exact_keys(payload, ("error_code", "error"), "error event")
        code = str(payload.get("error_code") or "").strip()
        message = str(payload.get("error") or "").strip()
        if code not in ERROR_CODES or not message:
            raise ProtocolError("an error event needs error_code and error")
    elif kind == "lifecycle":
        _exact_keys(payload, ("op", "status"), "lifecycle event")
        _one_of("event", "op", str(payload.get("op") or ""), LIFECYCLE_OPS)
        if not str(payload.get("status") or "").strip():
            raise ProtocolError("a lifecycle event needs status")


# --- running set --------------------------------------------------------------


def running_set_document(names: Sequence[str]) -> str:
    """JSON array of graph stems, in start order, for ``graphs/RUNNING``."""
    clean: list[str] = []
    for name in names:
        graph = require_graph(name)
        if graph not in clean:
            clean.append(graph)
    return json.dumps(clean, indent=2) + "\n"


def parse_running_set(text: str) -> tuple[str, ...]:
    try:
        loaded = json.loads(text or "")
    except json.JSONDecodeError as exc:
        raise ProtocolError("RUNNING must be a JSON array of graph names") from exc
    if not isinstance(loaded, list):
        raise ProtocolError("RUNNING must be a JSON array of graph names")
    clean: list[str] = []
    for item in loaded:
        graph = require_graph(item)
        if graph not in clean:
            clean.append(graph)
    return tuple(clean)


# --- unsettled factory work ---------------------------------------------------


def run_is_live(fields: Mapping[str, Any]) -> bool:
    """A ``CLOUDRUN`` or ``REMOTERUN`` hash that is still in progress.

    ``cancel_pending`` counts even when the status is already terminal: the
    run is still billing. Field names are the existing wire hashes; this
    function does not add any.
    """
    if not isinstance(fields, Mapping):
        raise ProtocolError("a run hash must be a mapping")
    if _flag(fields.get("cancel_pending")):
        return True
    return _text(fields.get("status")).strip() in _LIVE_STATUSES


def member_is_unsettled(
    *,
    queue_ids: Sequence[Any] = (),
    orders: Sequence[Mapping[str, Any]] = (),
    runs: Sequence[Mapping[str, Any]] = (),
) -> bool:
    """Whether a release must keep this member's back-end.

    ``queue_ids`` comes from ``CLOUDQUEUE:<member id>``. ``orders`` are the
    ``WORK`` hashes whose ``input_id`` is this member. ``runs`` are
    ``CLOUDRUN`` and ``REMOTERUN`` hashes. A run counts only when its
    ``order_id`` is one of those orders. A ``WORK`` hash with no live run is
    not unsettled: a leftover hash does not start work.
    """
    if any(_text(item).strip() for item in queue_ids):
        return True
    order_ids = {_text(order.get("order_id")).strip() for order in orders if isinstance(order, Mapping)}
    order_ids.discard("")
    for run in runs:
        if not isinstance(run, Mapping):
            continue
        if _text(run.get("order_id")).strip() not in order_ids:
            continue
        if run_is_live(run):
            return True
    return False


def unattributable_live_order_ids(
    runs: Sequence[Mapping[str, Any]],
    known_order_ids: Sequence[Any],
) -> tuple[str, ...]:
    """Live runs whose ``order_id`` is on no ``WORK`` hash.

    The Supervisor cannot tell which member owns these. On a crash reap it
    keeps back-ends that were ensure'd with ``factory=true`` while this tuple
    is non-empty, and still releases the others.
    """
    known = {_text(item).strip() for item in known_order_ids}
    known.discard("")
    found: list[str] = []
    for run in runs:
        if not isinstance(run, Mapping) or not run_is_live(run):
            continue
        order_id = _text(run.get("order_id")).strip()
        if order_id and order_id not in known and order_id not in found:
            found.append(order_id)
    return tuple(found)


# --- field helpers ------------------------------------------------------------


def _set(obj: Any, **values: Any) -> None:
    for name, value in values.items():
        object.__setattr__(obj, name, value)


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode()
    if value is None:
        return ""
    return str(value)


def _decode_keys(fields: Mapping[str, Any]) -> dict[str, Any]:
    return {_text(key): value for key, value in fields.items()}


def _take(kind: str, fields: Mapping[str, Any], allowed: frozenset[str]) -> dict[str, Any]:
    if not isinstance(fields, Mapping):
        raise ProtocolError(f"{kind} fields must be a mapping")
    fields = _decode_keys(fields)
    unknown = sorted(str(key) for key in fields if key not in allowed)
    if unknown:
        raise ProtocolError(f"{kind} has unknown field {unknown[0]}")
    missing = sorted(name for name in allowed if name not in fields)
    if missing:
        raise ProtocolError(f"{kind} requires {', '.join(missing)}")
    return dict(fields)


def _version(fields: Mapping[str, Any]) -> None:
    version = _text(fields.get("v")).strip()
    if version != PROTOCOL_VERSION:
        raise ProtocolError(f"unsupported runner protocol version {version!r}")


def _one_of(kind: str, field: str, value: Any, allowed: frozenset[str]) -> str:
    text = _text(value).strip()
    if text not in allowed:
        raise ProtocolError(
            f"{kind} {field}={text!r} is not one of {', '.join(sorted(allowed))}"
        )
    return text


def _correlation(value: Any) -> str:
    text = _text(value).strip()
    if not _CORRELATION.match(text):
        raise ProtocolError(f"correlation_id {value!r} must be 8..64 letters, digits, _ or -")
    return text


def _timestamp(value: Any) -> str:
    text = _text(value).strip()
    if not _TIMESTAMP.match(text):
        raise ProtocolError(f"timestamp {value!r} is not ISO-8601")
    return text


def _pid(value: Any, *, allow_empty: bool) -> str:
    text = _text(value).strip()
    if not text:
        if allow_empty:
            return ""
        raise ProtocolError("pid is required")
    if not text.isdigit() or text.startswith("0"):
        raise ProtocolError(f"pid {value!r} is not a process id")
    return text


def _endpoint(value: Any) -> str:
    text = _text(value).strip()
    if not _ENDPOINT.match(text):
        raise ProtocolError(f"node name {value!r} is not a catalog endpoint")
    return text


def _pin_name(value: Any) -> str:
    text = _text(value).strip()
    if not _PIN.match(text):
        raise ProtocolError(f"pin name {value!r} is not a pin")
    return text


def _action_name(value: Any) -> str:
    text = _text(value).strip()
    if not _ACTION.match(text):
        raise ProtocolError(f"action name {value!r} is not an action")
    return text


def _bool(kind: str, value: Any) -> bool:
    text = _text(value).strip()
    if text == "true":
        return True
    if text == "false":
        return False
    raise ProtocolError(f"{kind} boolean must be true or false, got {value!r}")


def _bool_text(value: bool) -> str:
    return "true" if value else "false"


def _outcome(ok: bool, error_code: Any, error: Any) -> None:
    code = _text(error_code).strip()
    message = _text(error).strip()
    if ok:
        if code or message:
            raise ProtocolError("an ok reply has an empty error_code and error")
        return
    if code not in ERROR_CODES:
        raise ProtocolError(f"error_code {code!r} is not a runner error")
    if not message:
        raise ProtocolError("a failed reply needs an error message")


def _epoch(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 10**14:
        raise ProtocolError(f"clock value {value!r} is not epoch milliseconds")
    return value


def _flag(value: Any) -> bool:
    text = _text(value).strip().lower()
    return text in {"1", "true", "yes", "y", "on"}


def _dump(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ProtocolError("value is not JSON") from exc


def _load_json(value: Any, what: str) -> Any:
    try:
        return json.loads(_text(value))
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"{what} is not JSON") from exc


def _json_copy(value: Any, what: str) -> Any:
    try:
        return json.loads(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ProtocolError(f"{what} is not JSON") from exc


def _load_object(value: Any, what: str) -> dict[str, Any]:
    loaded = _load_json(value, what)
    return _json_object(loaded, what)


def _json_object(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ProtocolError(f"{what} must be a JSON object")
    copied = _json_copy(dict(value), what)
    if not isinstance(copied, dict):
        raise ProtocolError(f"{what} must be a JSON object")
    return copied


def _parameter_map(value: Mapping[str, Any]) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise ProtocolError("parameters must be an object")
    out: dict[str, str] = {}
    for key, raw in value.items():
        name = _text(key).strip()
        if not name:
            raise ProtocolError("parameter names must be non-empty")
        out[name] = _parameter_value(raw)
    return out


def _parameter_value(value: Any) -> str:
    if isinstance(value, bool) or isinstance(value, (list, dict)):
        raise ProtocolError("a parameter value must be a string or a number")
    if value is None:
        return ""
    if isinstance(value, float) and (value != value or abs(value) == float("inf")):
        raise ProtocolError("a parameter value must be finite")
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode()
    raise ProtocolError("a parameter value must be a string or a number")


def _parse_parameters(value: Any) -> dict[str, str]:
    text = _text(value).strip()
    if not text:
        return {}
    return _parse_parameters_object(_load_object(text, "parameters"))


def _parse_parameters_object(value: Mapping[str, Any]) -> dict[str, str]:
    return _parameter_map(value)


def _data_map(value: Mapping[str, Any]) -> dict[str, Any]:
    copied = _json_object(value, "data")
    for size in ("width", "height"):
        if size in copied and (
            isinstance(copied[size], bool) or not isinstance(copied[size], (int, float))
        ):
            raise ProtocolError(f"data.{size} must be a number")
        if size in copied and isinstance(copied[size], float):
            number = float(copied[size])
            if number != number or abs(number) == float("inf"):
                raise ProtocolError(f"data.{size} must be finite")
    return copied


def _position(value: Any, *, required: bool) -> tuple[float, float]:
    if not required and (value is None or value == () or value == []):
        return ()
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ProtocolError("position must be a pair of numbers")
    return (_finite_number(value[0], "position"), _finite_number(value[1], "position"))


def _finite_number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProtocolError(f"{what} must be a number")
    number = float(value)
    if number != number or abs(number) == float("inf"):
        raise ProtocolError(f"{what} must be finite")
    return number
