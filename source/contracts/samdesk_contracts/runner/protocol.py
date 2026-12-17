"""Graph-runner protocol, version 1: keys, message builders, parsers, validation.

``source/contracts/redis/runner.md`` is the design record; this module is its
executable half. Every writer builds its fields here and every reader parses
them here, so a field rename is one edit and a malformed message fails at the
writer.

Pure: no Redis client, no Dear PyGui. Builders return ``dict[str, str]`` ready
for ``XADD`` / ``HSET``; parsers accept what Redis hands back
(``decode_responses=True``) and raise :class:`ProtocolError`.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from samdesk_contracts.node_runtime import HEARTBEAT_INTERVAL_SEC, HEARTBEAT_TTL_SEC
from samdesk_contracts.runner.kinds import canonical_kind
from samdesk_contracts.wire._fields import BOOL_FALSE, BOOL_TRUE, bool_field

VERSION = "1"

# --- keys -------------------------------------------------------------------

PREFIX = "RUNNER:"
LIFECYCLE_STREAM = "RUNNER:LIFECYCLE"
BACKEND_STREAM = "RUNNER:BACKEND"
GRAPHS_KEY = "RUNNER:GRAPHS"


def control_stream(graph: str) -> str:
    return f"RUNNER:CONTROL:{check_graph(graph)}"


def design_stream(graph: str) -> str:
    return f"RUNNER:DESIGN:{check_graph(graph)}"


def action_stream(graph: str) -> str:
    return f"RUNNER:ACTION:{check_graph(graph)}"


def events_stream(graph: str) -> str:
    return f"RUNNER:EVENTS:{check_graph(graph)}"


def state_key(graph: str) -> str:
    return f"RUNNER:STATE:{check_graph(graph)}"


def member_key(graph: str, member_id: str) -> str:
    return f"RUNNER:MEMBER:{check_graph(graph)}:{check_member_id(member_id)}"


def kept_key(graph: str, member_id: str) -> str:
    """``RUNNER:KEPT:<graph>:<member_id>``: a member snapshot a clean stop left for the next start."""
    return f"RUNNER:KEPT:{check_graph(graph)}:{check_member_id(member_id)}"


def heartbeat_key(graph: str) -> str:
    return f"RUNNER:HB:{check_graph(graph)}"


def reply_key(request_id: str) -> str:
    return f"RUNNER:REPLY:{check_request_id(request_id)}"


# --- timing and sizes -------------------------------------------------------

STREAM_MAXLEN = 1_000  # XADD MAXLEN ~ on every request stream
EVENTS_MAXLEN = 10_000  # XADD MAXLEN ~ on RUNNER:EVENTS:<graph>
REPLY_TTL_SEC = 60  # EXPIRE on RUNNER:REPLY:<id> after the reply is written
RUNNER_HEARTBEAT_INTERVAL_SEC = HEARTBEAT_INTERVAL_SEC  # same cadence as NODEHB
RUNNER_HEARTBEAT_TTL_SEC = HEARTBEAT_TTL_SEC
REDIS_DOWN_EXIT_SEC = 20.0  # a runner that cannot reach Redis this long exits
MEMBER_PUBLISH_MIN_SEC = 0.1  # at most 10 member writes per second per member
KEPT_TTL_SEC = 30 * 24 * 3600  # a kept snapshot of a graph nobody starts again expires

SUPERVISOR_GROUP = "supervisor"  # reads RUNNER:LIFECYCLE and RUNNER:BACKEND
RUNNER_GROUP = "runner"  # reads RUNNER:CONTROL / DESIGN / ACTION:<graph>

ENV_RUNNER_ID = "SAMDESK_RUNNER_ID"
ENV_GRAPH = "SAMDESK_GRAPH"

# --- families and ops -------------------------------------------------------

LIFECYCLE = "lifecycle"
BACKEND = "backend"
CONTROL = "control"
DESIGN = "design"
ACTION = "action"
FAMILIES = (LIFECYCLE, BACKEND, CONTROL, DESIGN, ACTION)

DEFAULT_TIMEOUT_MS: Mapping[str, int] = {
    LIFECYCLE: 30_000,
    BACKEND: 10_000,
    CONTROL: 10_000,
    DESIGN: 5_000,
    ACTION: 15_000,
}
MAX_TIMEOUT_MS = 120_000

# Field types: ``id`` member id, ``text`` non-empty string, ``bool``,
# ``object`` JSON object, ``params`` JSON object of strings, ``point`` JSON
# ``[x, y]``, ``member`` a graph-file member record, ``connection`` a
# graph-file connection record. A trailing ``?`` makes the field optional.
OPS: Mapping[str, Mapping[str, Mapping[str, str]]] = {
    LIFECYCLE: {
        "start": {"create": "bool?"},
        "stop": {"forget": "bool?"},
        "reload": {},
    },
    BACKEND: {
        "ensure": {"member_id": "id", "endpoint": "text", "parameters": "params"},
        "release": {"member_id": "id"},
    },
    CONTROL: {
        "stop": {},
        "reload": {},
    },
    DESIGN: {
        "add_member": {"member": "member"},
        "remove_member": {"member_id": "id"},
        "connect": {"connection": "connection"},
        "disconnect": {"connection": "connection"},
        "set_parameters": {"member_id": "id", "parameters": "params"},
        "place": {"member_id": "id", "position": "point", "size": "point?"},
        "rename": {"member_id": "id", "nickname": "text"},
        "save": {},
    },
    ACTION: {
        "call": {"member_id": "id", "action": "text", "args": "object?"},
    },
}

# --- statuses and errors ----------------------------------------------------

GRAPH_STARTING = "starting"
GRAPH_RUNNING = "running"
GRAPH_RELOADING = "reloading"
GRAPH_STOPPING = "stopping"
GRAPH_FAILED = "failed"
GRAPH_STATUSES = frozenset(
    {GRAPH_STARTING, GRAPH_RUNNING, GRAPH_RELOADING, GRAPH_STOPPING, GRAPH_FAILED}
)

MEMBER_OK = "ok"
MEMBER_NO_MODEL = "no_model"
MEMBER_ERROR = "error"
MEMBER_STATUSES = frozenset({MEMBER_OK, MEMBER_NO_MODEL, MEMBER_ERROR})

E_BAD_VERSION = "bad_version"
E_BAD_REQUEST = "bad_request"
E_UNKNOWN_GRAPH = "unknown_graph"
E_UNKNOWN_MEMBER = "unknown_member"
E_UNKNOWN_ACTION = "unknown_action"
E_NOT_RUNNING = "not_running"
E_CONFLICT = "conflict"
E_EXPIRED = "expired"
E_FAILED = "failed"
E_TIMEOUT = "timeout"  # written only by a requester, never on the wire
E_REDIS_DOWN = "redis_down"  # written only by a requester or a log line
ERROR_CODES = frozenset(
    {
        E_BAD_VERSION,
        E_BAD_REQUEST,
        E_UNKNOWN_GRAPH,
        E_UNKNOWN_MEMBER,
        E_UNKNOWN_ACTION,
        E_NOT_RUNNING,
        E_CONFLICT,
        E_EXPIRED,
        E_FAILED,
        E_TIMEOUT,
        E_REDIS_DOWN,
    }
)

EV_STATUS = "status"
EV_DESIGN = "design"
EV_MEMBER = "member"
EV_WHEN = "when"
EV_ERROR = "error"
EVENT_TYPES = frozenset({EV_STATUS, EV_DESIGN, EV_MEMBER, EV_WHEN, EV_ERROR})


class ProtocolError(ValueError):
    """A message does not fit protocol version 1.

    ``code`` is one of :data:`ERROR_CODES`, so a replier can copy it into its
    error reply unchanged.
    """

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _bad(detail: str) -> ProtocolError:
    return ProtocolError(E_BAD_REQUEST, detail)


# --- identifiers ------------------------------------------------------------

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_REQUEST_ID = re.compile(r"^[0-9a-f]{32}$")
_ENTRY_ID = re.compile(r"^(\d+)-(\d+)$")


def check_graph(name: Any) -> str:
    """A graph name is its file stem: non-empty, trimmed, no ``:``, slash, or control character."""
    text = "" if name is None else str(name)
    if (
        not text
        or text != text.strip()
        or len(text) > 128
        or any(ch in text for ch in ":/\\")
        or _CONTROL.search(text)
    ):
        raise _bad(f"bad graph name {name!r}")
    return text


def check_member_id(member_id: Any) -> str:
    """A member id is non-empty, at most 128 characters, with no ``:`` or whitespace."""
    text = "" if member_id is None else str(member_id)
    if not text or len(text) > 128 or ":" in text or any(ch.isspace() for ch in text):
        raise _bad(f"bad member id {member_id!r}")
    return text


def check_request_id(request_id: Any) -> str:
    text = "" if request_id is None else str(request_id)
    if not _REQUEST_ID.match(text):
        raise _bad(f"bad request id {request_id!r} (32 lowercase hex)")
    return text


def new_request_id() -> str:
    return uuid.uuid4().hex


# --- deadlines --------------------------------------------------------------


def entry_ms(entry_id: Any) -> int:
    """Milliseconds part of a Redis stream entry id (``1700000000000-0``)."""
    match = _ENTRY_ID.match(str(entry_id or ""))
    if not match:
        raise _bad(f"bad stream entry id {entry_id!r}")
    return int(match.group(1))


def is_expired(entry_id: Any, timeout_ms: int, now_ms: int) -> bool:
    """True when a request read now is past its deadline and must not run.

    The deadline is the entry id's time (Redis server clock at ``XADD``) plus
    ``timeout_ms``. ``now_ms`` comes from Redis ``TIME``, so requester, replier
    and Redis may sit on different clocks.
    """
    return int(now_ms) > entry_ms(entry_id) + int(timeout_ms)


# --- JSON fields ------------------------------------------------------------


def dump_json(value: Any) -> str:
    """Compact JSON for one field. Raises :class:`ProtocolError` on a value JSON cannot hold."""
    try:
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise _bad(f"value is not JSON: {exc}") from exc


def load_json(name: str, raw: Any) -> Any:
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError) as exc:
        raise _bad(f"{name} is not JSON: {exc}") from exc


def _object(name: str, value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        value = load_json(name, value)
    if not isinstance(value, Mapping):
        raise _bad(f"{name} must be a JSON object")
    out = dict(value)
    for key in out:
        if not isinstance(key, str):
            raise _bad(f"{name} keys must be strings")
    dump_json(out)  # refuse what cannot round-trip
    return out


def _params(name: str, value: Any) -> dict[str, str]:
    out = _object(name, value)
    for key, item in out.items():
        if not isinstance(item, str):
            raise _bad(f"{name}.{key} must be a string, got {type(item).__name__}")
    return out


def _point(name: str, value: Any) -> list[float]:
    if isinstance(value, str):
        value = load_json(name, value)
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            for v in value
        )
    ):
        raise _bad(f"{name} must be [x, y] numbers")
    return [float(value[0]), float(value[1])]


def check_member(value: Any) -> dict[str, Any]:
    """A member record in graph-file shape. Unknown keys are kept as they are."""
    member = _object("member", value)
    check_member_id(member.get("member_id"))
    if not isinstance(member.get("node_name"), str) or not member["node_name"].strip():
        raise _bad("member.node_name is required")
    member["position"] = _point("member.position", member.get("position"))
    if "parameters" in member:
        member["parameters"] = _params("member.parameters", member["parameters"])
    if "data" in member and not isinstance(member["data"], Mapping):
        raise _bad("member.data must be an object")
    return member


def _end(name: str, value: Any, role: str) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise _bad(f"{name} must be an object")
    pin = value.get("name")
    if not isinstance(pin, str) or not pin.strip():
        raise _bad(f"{name}.name is required")
    if value.get("role") != role:
        raise _bad(f"{name}.role must be {role!r}")
    return {"member_id": check_member_id(value.get("member_id")), "name": pin, "role": role}


def check_connection(value: Any) -> dict[str, Any]:
    """A connection record in graph-file shape; a legacy kind is seated on the live kind."""
    conn = _object("connection", value)
    try:
        kind = canonical_kind(conn.get("kind"))
    except ValueError as exc:
        raise _bad(f"connection.kind: {exc}") from exc
    return {
        "src": _end("connection.src", conn.get("src"), "out"),
        "dst": _end("connection.dst", conn.get("dst"), "in"),
        "kind": kind,
    }


def _decode(kind: str, name: str, raw: Any) -> Any:
    if kind == "id":
        return check_member_id(raw)
    if kind == "text":
        text = "" if raw is None else str(raw)
        if not text.strip():
            raise _bad(f"{name} is required")
        return text
    if kind == "bool":
        try:
            return bool_field(raw) == BOOL_TRUE
        except ValueError as exc:
            raise _bad(f"{name}: {exc}") from exc
    if kind == "object":
        return _object(name, raw)
    if kind == "params":
        return _params(name, raw)
    if kind == "point":
        return _point(name, raw)
    if kind == "member":
        return check_member(raw)
    if kind == "connection":
        return check_connection(raw)
    raise AssertionError(kind)


def _encode(kind: str, value: Any) -> str:
    if kind in ("id", "text"):
        return str(value)
    if kind == "bool":
        return BOOL_TRUE if value else BOOL_FALSE
    return dump_json(value)


# --- version ----------------------------------------------------------------


def check_version(fields: Mapping[str, Any]) -> None:
    got = fields.get("v")
    if str(got or "") != VERSION:
        raise ProtocolError(E_BAD_VERSION, f"protocol version {got!r}; this side speaks {VERSION}")


# --- requests ---------------------------------------------------------------


@dataclass(frozen=True)
class Request:
    """One request on a lifecycle, back-end, control, design, or action stream.

    ``body`` holds the op's fields decoded (``member`` and ``args`` are dicts,
    ``create`` a bool). An optional field that was not sent is absent.
    """

    family: str
    op: str
    graph: str
    id: str
    timeout_ms: int
    body: Mapping[str, Any] = field(default_factory=dict)
    sender: str = ""

    @property
    def stream(self) -> str:
        if self.family == LIFECYCLE:
            return LIFECYCLE_STREAM
        if self.family == BACKEND:
            return BACKEND_STREAM
        return {CONTROL: control_stream, DESIGN: design_stream, ACTION: action_stream}[
            self.family
        ](self.graph)

    @property
    def reply_key(self) -> str:
        return reply_key(self.id)

    def fields(self) -> dict[str, str]:
        """The ``XADD`` fields."""
        out = {
            "v": VERSION,
            "type": "request",
            "family": self.family,
            "op": self.op,
            "id": self.id,
            "graph": self.graph,
            "timeout_ms": str(self.timeout_ms),
        }
        if self.sender:
            out["sender"] = self.sender
        spec = OPS[self.family][self.op]
        for name, value in self.body.items():
            out[name] = _encode(spec[name].rstrip("?"), value)
        return out


def _timeout(raw: Any) -> int:
    try:
        value = int(str(raw))
    except (TypeError, ValueError):
        raise _bad(f"timeout_ms {raw!r} is not an integer") from None
    if not 0 < value <= MAX_TIMEOUT_MS:
        raise _bad(f"timeout_ms must be 1..{MAX_TIMEOUT_MS}, got {value}")
    return value


def parse_request(fields: Mapping[str, Any], family: Optional[str] = None) -> Request:
    """Validate and decode one request entry.

    Pass ``family`` when reading a stream that carries only one family; a
    request on the wrong stream is refused. Unknown extra fields are ignored,
    so a later minor addition does not break an older reader.
    """
    check_version(fields)
    if fields.get("type") != "request":
        raise _bad(f"type {fields.get('type')!r} is not 'request'")
    got_family = str(fields.get("family") or "")
    if got_family not in OPS:
        raise _bad(f"unknown family {got_family!r}")
    if family is not None and got_family != family:
        raise _bad(f"a {got_family} request on the {family} stream")
    op = str(fields.get("op") or "")
    spec = OPS[got_family].get(op)
    if spec is None:
        raise _bad(f"{got_family} has no op {op!r}; ops: {', '.join(sorted(OPS[got_family]))}")
    body: dict[str, Any] = {}
    for name, kind in spec.items():
        optional = kind.endswith("?")
        raw = fields.get(name)
        if raw is None or (optional and raw == ""):
            if optional:
                continue
            raise _bad(f"{got_family} {op} requires {name}")
        body[name] = _decode(kind.rstrip("?"), name, raw)
    if got_family == DESIGN and op == "set_parameters" and not body["parameters"]:
        raise _bad("set_parameters needs at least one parameter")
    return Request(
        family=got_family,
        op=op,
        graph=check_graph(fields.get("graph")),
        id=check_request_id(fields.get("id")),
        timeout_ms=_timeout(fields.get("timeout_ms")),
        body=body,
        sender=str(fields.get("sender") or ""),
    )


def request(
    family: str,
    op: str,
    graph: str,
    *,
    timeout_ms: Optional[int] = None,
    sender: str = "",
    request_id: Optional[str] = None,
    **body: Any,
) -> Request:
    """Build a validated request. ``body`` names the op's fields; ``None`` leaves an optional one out."""
    if family not in OPS or op not in OPS[family]:
        raise _bad(f"unknown request {family}/{op}")
    spec = OPS[family][op]
    unknown = sorted(set(body) - set(spec))
    if unknown:
        raise _bad(f"{family} {op} does not take {', '.join(unknown)}")
    draft = Request(
        family=family,
        op=op,
        graph=graph,
        id=request_id or new_request_id(),
        timeout_ms=DEFAULT_TIMEOUT_MS[family] if timeout_ms is None else timeout_ms,
        body={k: v for k, v in body.items() if v is not None},
        sender=sender,
    )
    # Round-trip through the parser: the writer is the cheap place to fail.
    try:
        fields = draft.fields()
    except KeyError as exc:  # pragma: no cover - guarded by ``unknown`` above
        raise _bad(f"unknown field {exc}") from exc
    return parse_request(fields, family)


# Typed builders, one per message. Each returns a :class:`Request`.


def lifecycle_start(graph: str, *, create: bool = False, **kw: Any) -> Request:
    return request(LIFECYCLE, "start", graph, create=create or None, **kw)


def lifecycle_stop(graph: str, *, forget: bool = False, **kw: Any) -> Request:
    return request(LIFECYCLE, "stop", graph, forget=forget or None, **kw)


def lifecycle_reload(graph: str, **kw: Any) -> Request:
    return request(LIFECYCLE, "reload", graph, **kw)


def backend_ensure(
    graph: str, member_id: str, endpoint: str, parameters: Mapping[str, str], **kw: Any
) -> Request:
    """Ask the Supervisor to keep this member's back-end running.

    ``MEMBER_ID`` is set in ``parameters`` as the canvas does today, so the
    back-end listens on ``WORK:<member_id>``.
    """
    params = dict(parameters)
    params["MEMBER_ID"] = member_id
    return request(
        BACKEND, "ensure", graph, member_id=member_id, endpoint=endpoint, parameters=params, **kw
    )


def backend_release(graph: str, member_id: str, **kw: Any) -> Request:
    return request(BACKEND, "release", graph, member_id=member_id, **kw)


def control_stop(graph: str, **kw: Any) -> Request:
    return request(CONTROL, "stop", graph, **kw)


def control_reload(graph: str, **kw: Any) -> Request:
    return request(CONTROL, "reload", graph, **kw)


def design_add_member(graph: str, member: Mapping[str, Any], **kw: Any) -> Request:
    return request(DESIGN, "add_member", graph, member=dict(member), **kw)


def design_remove_member(graph: str, member_id: str, **kw: Any) -> Request:
    return request(DESIGN, "remove_member", graph, member_id=member_id, **kw)


def design_connect(graph: str, connection: Mapping[str, Any], **kw: Any) -> Request:
    return request(DESIGN, "connect", graph, connection=dict(connection), **kw)


def design_disconnect(graph: str, connection: Mapping[str, Any], **kw: Any) -> Request:
    return request(DESIGN, "disconnect", graph, connection=dict(connection), **kw)


def design_set_parameters(
    graph: str, member_id: str, parameters: Mapping[str, str], **kw: Any
) -> Request:
    return request(
        DESIGN, "set_parameters", graph, member_id=member_id, parameters=dict(parameters), **kw
    )


def design_place(
    graph: str,
    member_id: str,
    position: tuple[float, float] | list[float],
    size: tuple[float, float] | list[float] | None = None,
    **kw: Any,
) -> Request:
    return request(
        DESIGN,
        "place",
        graph,
        member_id=member_id,
        position=list(position),
        size=None if size is None else list(size),
        **kw,
    )


def design_rename(graph: str, member_id: str, nickname: str, **kw: Any) -> Request:
    return request(DESIGN, "rename", graph, member_id=member_id, nickname=nickname, **kw)


def design_save(graph: str, **kw: Any) -> Request:
    return request(DESIGN, "save", graph, **kw)


def action_call(
    graph: str,
    member_id: str,
    action: str,
    args: Optional[Mapping[str, Any]] = None,
    **kw: Any,
) -> Request:
    return request(
        ACTION,
        "call",
        graph,
        member_id=member_id,
        action=action,
        args=None if args is None else dict(args),
        **kw,
    )


# --- replies ----------------------------------------------------------------


@dataclass(frozen=True)
class Reply:
    """The answer to one request, on ``RUNNER:REPLY:<id>``."""

    id: str
    ok: bool
    result: Any = None
    error: str = ""
    detail: str = ""

    def fields(self) -> dict[str, str]:
        return {
            "v": VERSION,
            "type": "reply",
            "id": self.id,
            "ok": BOOL_TRUE if self.ok else BOOL_FALSE,
            "result": dump_json(self.result),
            "error": self.error,
            "detail": self.detail,
        }


def reply_ok(request_id: str, result: Any = None) -> Reply:
    dump_json(result)
    return Reply(id=check_request_id(request_id), ok=True, result=result)


def reply_error(request_id: str, code: str, detail: str) -> Reply:
    if code not in ERROR_CODES:
        raise _bad(f"unknown error code {code!r}")
    return Reply(id=check_request_id(request_id), ok=False, error=code, detail=str(detail))


def timeout_reply(request_id: str) -> Reply:
    """What a requester reports when no reply arrived in time. Never written to Redis."""
    return reply_error(request_id, E_TIMEOUT, "no reply before the deadline; the outcome is unknown")


def parse_reply(fields: Mapping[str, Any]) -> Reply:
    check_version(fields)
    if fields.get("type") != "reply":
        raise _bad(f"type {fields.get('type')!r} is not 'reply'")
    try:
        ok = bool_field(fields.get("ok")) == BOOL_TRUE
    except ValueError as exc:
        raise _bad(f"ok: {exc}") from exc
    error = str(fields.get("error") or "")
    if ok == bool(error):
        raise _bad("a reply has an error code exactly when ok is false")
    if error and error not in ERROR_CODES:
        raise _bad(f"unknown error code {error!r}")
    raw = fields.get("result")
    return Reply(
        id=check_request_id(fields.get("id")),
        ok=ok,
        result=None if raw in (None, "") else load_json("result", raw),
        error=error,
        detail=str(fields.get("detail") or ""),
    )


# --- snapshots --------------------------------------------------------------


def _status(value: Any, allowed: frozenset[str], what: str) -> str:
    text = str(value or "")
    if text not in allowed:
        raise _bad(f"{what} status {text!r} is not one of {', '.join(sorted(allowed))}")
    return text


def _int(name: str, raw: Any) -> int:
    try:
        return int(str(raw))
    except (TypeError, ValueError):
        raise _bad(f"{name} {raw!r} is not an integer") from None


@dataclass(frozen=True)
class GraphSnapshot:
    """``RUNNER:STATE:<graph>``: what the runner is running right now."""

    graph: str
    runner_id: str
    status: str
    rev: int
    document: Mapping[str, Any]
    path: str = ""
    started_at: str = ""

    def fields(self) -> dict[str, str]:
        _status(self.status, GRAPH_STATUSES, "graph")
        doc = _object("document", self.document)
        return {
            "v": VERSION,
            "graph": check_graph(self.graph),
            "runner_id": self.runner_id,
            "status": self.status,
            "rev": str(int(self.rev)),
            "document": dump_json(doc),
            "path": self.path,
            "started_at": self.started_at,
        }


def parse_graph_snapshot(fields: Mapping[str, Any]) -> GraphSnapshot:
    check_version(fields)
    return GraphSnapshot(
        graph=check_graph(fields.get("graph")),
        runner_id=str(fields.get("runner_id") or ""),
        status=_status(fields.get("status"), GRAPH_STATUSES, "graph"),
        rev=_int("rev", fields.get("rev")),
        document=_object("document", fields.get("document") or "{}"),
        path=str(fields.get("path") or ""),
        started_at=str(fields.get("started_at") or ""),
    )


@dataclass(frozen=True)
class MemberSnapshot:
    """``RUNNER:MEMBER:<graph>:<member_id>``: one member, as a view renders it.

    ``state`` is ``NodeModel.state()``. ``outputs`` holds the latest value of
    each value or packet output, by pin name. ``parameters`` are the live
    graph parameters. ``backends`` maps endpoint to the back-end's
    ``unique_id``.
    """

    graph: str
    member_id: str
    node_name: str
    status: str
    state: Mapping[str, Any] = field(default_factory=dict)
    outputs: Mapping[str, Any] = field(default_factory=dict)
    parameters: Mapping[str, str] = field(default_factory=dict)
    backends: Mapping[str, str] = field(default_factory=dict)
    error: str = ""

    def fields(self) -> dict[str, str]:
        _status(self.status, MEMBER_STATUSES, "member")
        return {
            "v": VERSION,
            "graph": check_graph(self.graph),
            "member_id": check_member_id(self.member_id),
            "node_name": self.node_name,
            "status": self.status,
            "state": dump_json(_object("state", self.state)),
            "outputs": dump_json(_object("outputs", self.outputs)),
            "parameters": dump_json(_params("parameters", self.parameters)),
            "backends": dump_json(_params("backends", self.backends)),
            "error": self.error,
        }


def parse_member_snapshot(fields: Mapping[str, Any]) -> MemberSnapshot:
    check_version(fields)
    return MemberSnapshot(
        graph=check_graph(fields.get("graph")),
        member_id=check_member_id(fields.get("member_id")),
        node_name=str(fields.get("node_name") or ""),
        status=_status(fields.get("status"), MEMBER_STATUSES, "member"),
        state=_object("state", fields.get("state") or "{}"),
        outputs=_object("outputs", fields.get("outputs") or "{}"),
        parameters=_params("parameters", fields.get("parameters") or "{}"),
        backends=_params("backends", fields.get("backends") or "{}"),
        error=str(fields.get("error") or ""),
    )


@dataclass(frozen=True)
class Heartbeat:
    """``RUNNER:HB:<graph>``: refreshed every 5 s with a 15 s TTL."""

    graph: str
    runner_id: str
    pid: int
    host: str
    status: str
    beat_at: str

    def fields(self) -> dict[str, str]:
        _status(self.status, GRAPH_STATUSES, "graph")
        return {
            "v": VERSION,
            "graph": check_graph(self.graph),
            "runner_id": self.runner_id,
            "pid": str(int(self.pid)),
            "host": self.host,
            "status": self.status,
            "beat_at": self.beat_at,
        }


def parse_heartbeat(fields: Mapping[str, Any]) -> Heartbeat:
    check_version(fields)
    return Heartbeat(
        graph=check_graph(fields.get("graph")),
        runner_id=str(fields.get("runner_id") or ""),
        pid=_int("pid", fields.get("pid")),
        host=str(fields.get("host") or ""),
        status=_status(fields.get("status"), GRAPH_STATUSES, "graph"),
        beat_at=str(fields.get("beat_at") or ""),
    )


# --- events -----------------------------------------------------------------


@dataclass(frozen=True)
class Event:
    """One entry on ``RUNNER:EVENTS:<graph>``.

    ``body`` by type: ``status`` → ``status``, ``detail``; ``design`` →
    ``rev`` (int); ``member`` → ``member`` (a :class:`MemberSnapshot`);
    ``when`` → ``member_id``, ``pin``; ``error`` → ``member_id`` (``""`` for
    the runner itself), ``code``, ``detail``.
    """

    type: str
    graph: str
    body: Mapping[str, Any] = field(default_factory=dict)


def status_event(graph: str, status: str, detail: str = "") -> dict[str, str]:
    _status(status, GRAPH_STATUSES, "graph")
    return {"v": VERSION, "type": EV_STATUS, "graph": check_graph(graph), "status": status, "detail": detail}


def design_event(graph: str, rev: int) -> dict[str, str]:
    return {"v": VERSION, "type": EV_DESIGN, "graph": check_graph(graph), "rev": str(int(rev))}


def member_event(snapshot: MemberSnapshot) -> dict[str, str]:
    """The member's whole snapshot. Applying it twice is harmless."""
    return {**snapshot.fields(), "type": EV_MEMBER}


def when_event(graph: str, member_id: str, pin: str) -> dict[str, str]:
    if not str(pin or "").strip():
        raise _bad("when event needs a pin")
    return {
        "v": VERSION,
        "type": EV_WHEN,
        "graph": check_graph(graph),
        "member_id": check_member_id(member_id),
        "pin": pin,
    }


def error_event(graph: str, code: str, detail: str, member_id: str = "") -> dict[str, str]:
    if code not in ERROR_CODES:
        raise _bad(f"unknown error code {code!r}")
    return {
        "v": VERSION,
        "type": EV_ERROR,
        "graph": check_graph(graph),
        "member_id": check_member_id(member_id) if member_id else "",
        "code": code,
        "detail": detail,
    }


def parse_event(fields: Mapping[str, Any]) -> Event:
    check_version(fields)
    kind = str(fields.get("type") or "")
    graph = check_graph(fields.get("graph"))
    if kind == EV_STATUS:
        body: dict[str, Any] = {
            "status": _status(fields.get("status"), GRAPH_STATUSES, "graph"),
            "detail": str(fields.get("detail") or ""),
        }
    elif kind == EV_DESIGN:
        body = {"rev": _int("rev", fields.get("rev"))}
    elif kind == EV_MEMBER:
        body = {"member": parse_member_snapshot(fields)}
    elif kind == EV_WHEN:
        pin = str(fields.get("pin") or "")
        if not pin:
            raise _bad("when event needs a pin")
        body = {"member_id": check_member_id(fields.get("member_id")), "pin": pin}
    elif kind == EV_ERROR:
        code = str(fields.get("code") or "")
        if code not in ERROR_CODES:
            raise _bad(f"unknown error code {code!r}")
        member = str(fields.get("member_id") or "")
        body = {
            "member_id": check_member_id(member) if member else "",
            "code": code,
            "detail": str(fields.get("detail") or ""),
        }
    else:
        raise _bad(f"unknown event type {kind!r}")
    return Event(type=kind, graph=graph, body=body)
