"""Runner protocol primitives: names, limits, and field checks.

The design record is ``source/contracts/redis/runner.md``. Messages and
``NodeModel`` live beside this module. Nothing here opens a socket.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence
from uuid import uuid4

PROTOCOL_VERSION = "1"

# Global streams. One Supervisor consumes each.
LIFECYCLE_STREAM = "RUNNER:LIFECYCLE"
BACKEND_STREAM = "RUNNER:BACKEND"

# Per-graph streams and hashes. The suffix is the graph stem, then ``:`` and
# a member id or correlation id where the key says so.
DESIGN_PREFIX = "RUNNER:DESIGN:"
ACTION_PREFIX = "RUNNER:ACTION:"
CONTROL_PREFIX = "RUNNER:CONTROL:"
REPLY_PREFIX = "RUNNER:REPLY:"
STATE_PREFIX = "RUNNER:STATE:"
EVENT_PREFIX = "RUNNER:EVENT:"
ERROR_PREFIX = "RUNNER:ERROR:"
HEARTBEAT_PREFIX = "RUNNER:HB:"

# Group names are per stream. ``supervisor`` matches the launch streams' group
# name; it is not the same consumer group.
SUPERVISOR_CONSUMER_GROUP = "supervisor"
RUNNER_CONSUMER_GROUP = "runner"
RUNNER_CONSUMER_NAME = "runner"

LIFECYCLE_MAXLEN = 1_000
BACKEND_MAXLEN = 10_000
DESIGN_MAXLEN = 1_000
ACTION_MAXLEN = 1_000
CONTROL_MAXLEN = 1_000
EVENT_MAXLEN = 1_000
ERROR_MAXLEN = 1_000

# How long a caller blocks on ``XREAD BLOCK`` for the matching reply.
LIFECYCLE_TIMEOUT_SEC = 30.0
BACKEND_TIMEOUT_SEC = 15.0
DESIGN_TIMEOUT_SEC = 5.0
ACTION_TIMEOUT_SEC = 30.0

# After a control ``stop``, the Supervisor tree-kills whatever is still alive.
STOP_GRACE_SEC = 3.0

# Process memory only. A restart forgets it. Not a Redis key.
IDEMPOTENCY_TTL_SEC = 120.0
# The reply stream key is expired so an abandoned caller does not leave it.
REPLY_TTL_SEC = 60

# Nominal rate for models that set ``wants_tick``. Not a frame tick.
TICK_HZ = 10

# Same rhythm as ``NODEHB``, on a different key.
HEARTBEAT_INTERVAL_SEC = 5.0
HEARTBEAT_TTL_SEC = 15
HEARTBEAT_GRACE_SEC = 20.0

MAX_FIELD_CHARS = 262_144
MAX_DETAIL_CHARS = 500
MAX_PARAMETER_CHARS = 4_096

TAG_PREFIX = "samdesk::"
MEMBER_TYPE = "samdesk"
RUNNING_FILENAME = "RUNNING"
RUNNER_LOGGER = "samdesk.runner"
REDIS_DOWN_LOG = "Redis down"

LIFECYCLE_OPS = ("start", "stop", "reload")
CONTROL_OPS = ("reload", "stop")
BACKEND_OPS = ("launch", "stop")
DESIGN_OPS = (
    "add_member",
    "remove_member",
    "connect",
    "disconnect",
    "set_parameters",
    "place",
    "save",
)
ACTION_OP = "call"

GRAPH_STATUSES = frozenset(
    {"starting", "running", "reloading", "stopping", "stopped", "error"}
)
HEARTBEAT_STATUSES = frozenset({"starting", "running", "reloading", "stopping"})
EVENT_KINDS = frozenset({"state", "when", "value", "address", "error", "lifecycle"})

ERR_BAD_MESSAGE = "bad_message"
ERR_UNKNOWN_OP = "unknown_op"
ERR_NOT_RUNNING = "not_running"
ERR_UNKNOWN_GRAPH = "unknown_graph"
ERR_UNKNOWN_MEMBER = "unknown_member"
ERR_UNKNOWN_NODE = "unknown_node"
ERR_UNKNOWN_PIN = "unknown_pin"
ERR_UNKNOWN_ACTION = "unknown_action"
ERR_BAD_ARGS = "bad_args"
ERR_ACTION_FAILED = "action_failed"
ERR_ACTION_RESULT = "action_result"
ERR_PARAMETERS_DIFFER = "parameters_differ"
ERR_KIND_MISMATCH = "kind_mismatch"
ERR_INPUT_TAKEN = "input_taken"
ERR_CORRELATION_CONFLICT = "correlation_conflict"
ERR_BACKEND_FAILED = "backend_failed"
ERR_SAVE_FAILED = "save_failed"
ERR_RELOAD_FAILED = "reload_failed"
ERR_MODEL_ERROR = "model_error"
ERR_TIMEOUT = "timeout"
ERR_NOT_JSON = "not_json"

KNOWN_ERROR_CODES = frozenset(
    {
        ERR_BAD_MESSAGE,
        ERR_UNKNOWN_OP,
        ERR_NOT_RUNNING,
        ERR_UNKNOWN_GRAPH,
        ERR_UNKNOWN_MEMBER,
        ERR_UNKNOWN_NODE,
        ERR_UNKNOWN_PIN,
        ERR_UNKNOWN_ACTION,
        ERR_BAD_ARGS,
        ERR_ACTION_FAILED,
        ERR_ACTION_RESULT,
        ERR_PARAMETERS_DIFFER,
        ERR_KIND_MISMATCH,
        ERR_INPUT_TAKEN,
        ERR_CORRELATION_CONFLICT,
        ERR_BACKEND_FAILED,
        ERR_SAVE_FAILED,
        ERR_RELOAD_FAILED,
        ERR_MODEL_ERROR,
        ERR_TIMEOUT,
        ERR_NOT_JSON,
    }
)

_TIMEOUTS = {
    "lifecycle": LIFECYCLE_TIMEOUT_SEC,
    "control": LIFECYCLE_TIMEOUT_SEC,
    "backend": BACKEND_TIMEOUT_SEC,
    "design": DESIGN_TIMEOUT_SEC,
    "action": ACTION_TIMEOUT_SEC,
}

_GRAPH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_IDENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_PIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_NODE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_OP = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_ACTION = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_PID = re.compile(r"^[1-9][0-9]{0,9}$")


class _Absent:
    """A reply field that was not sent. Distinct from JSON ``null``."""

    def __repr__(self) -> str:
        return "ABSENT"

    def __bool__(self) -> bool:
        return False


ABSENT = _Absent()


class RunnerProtocolError(ValueError):
    """A runner message, name, or value breaks protocol version 1.

    ``code`` is the token a ``RUNNER:ERROR`` entry and a failed reply use.
    """

    def __init__(self, message: str, *, code: str = ERR_BAD_MESSAGE) -> None:
        super().__init__(message)
        self.code = code


def timeout_sec(family: str) -> float:
    """Seconds a caller blocks for one request family. ``control`` shares lifecycle."""
    try:
        return _TIMEOUTS[family]
    except KeyError:
        raise RunnerProtocolError(f"unknown timeout family {family!r}") from None


def block_ms(seconds: float) -> int:
    """``XREAD BLOCK`` milliseconds. ``0`` would wait forever, so it is refused."""
    ms = int(float(seconds) * 1000)
    if ms < 1:
        raise RunnerProtocolError("timeout must be at least 1 ms")
    return ms


def utc_now(clock: datetime | None = None) -> str:
    """UTC timestamp at whole seconds, ``YYYY-MM-DDTHH:MM:SS+00:00``."""
    moment = clock or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        raise RunnerProtocolError("timestamp needs a timezone")
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def tag_prefix(member_id: str) -> str:
    """Hosted tag prefix today's action functions take first: ``samdesk::{member_id}``."""
    return f"{TAG_PREFIX}{member_id_text(member_id)}"


def runner_log_stem(graph: str) -> str:
    """Session log file stem: ``runner-<graph>.md`` under the Engine's log folder."""
    return f"runner-{graph_name(graph)}"


def graph_name(value: Any) -> str:
    """Graph file stem. No path, no colon, no ``..``."""
    text = _raw(value)
    if not _GRAPH.fullmatch(text) or ".." in text:
        raise RunnerProtocolError(f"graph {value!r} is not a graph name", code=ERR_UNKNOWN_GRAPH)
    return text


def member_id_text(value: Any) -> str:
    text = _raw(value)
    if not _IDENT.fullmatch(text) or ".." in text or ":" in text:
        raise RunnerProtocolError(
            f"member_id {value!r} is not a member id",
            code=ERR_UNKNOWN_MEMBER,
        )
    return text


def correlation_id_text(value: Any) -> str:
    text = _raw(value)
    if len(text) < 8 or not _IDENT.fullmatch(text):
        raise RunnerProtocolError(f"correlation_id {value!r} is not a correlation id")
    return text


def new_correlation_id() -> str:
    """A correlation id a caller can put on a request. 32 hex characters."""
    return uuid4().hex


def unique_id_text(value: Any, *, required: bool) -> str:
    """A Supervisor ``unique_id``. Launch sends none; stop sends the one launch returned."""
    text = _raw(value)
    if not text:
        if required:
            raise RunnerProtocolError("unique_id is required")
        return ""
    if not _IDENT.fullmatch(text) or ".." in text:
        raise RunnerProtocolError(f"unique_id {value!r} is not an id")
    return text


def pin_name(value: Any) -> str:
    text = _raw(value)
    if not _PIN.fullmatch(text):
        raise RunnerProtocolError(f"pin {value!r} is not a pin name", code=ERR_UNKNOWN_PIN)
    return text


def node_name_text(value: Any) -> str:
    text = _raw(value)
    if not _NODE.fullmatch(text):
        raise RunnerProtocolError(
            f"node {value!r} is not a node name",
            code=ERR_UNKNOWN_NODE,
        )
    return text


def reply_stream(correlation_id: str) -> str:
    return f"{REPLY_PREFIX}{correlation_id_text(correlation_id)}"


def design_stream(graph: str) -> str:
    return f"{DESIGN_PREFIX}{graph_name(graph)}"


def action_stream(graph: str) -> str:
    return f"{ACTION_PREFIX}{graph_name(graph)}"


def control_stream(graph: str) -> str:
    return f"{CONTROL_PREFIX}{graph_name(graph)}"


def event_stream(graph: str) -> str:
    return f"{EVENT_PREFIX}{graph_name(graph)}"


def error_stream(graph: str) -> str:
    return f"{ERROR_PREFIX}{graph_name(graph)}"


def heartbeat_key(graph: str) -> str:
    return f"{HEARTBEAT_PREFIX}{graph_name(graph)}"


def state_key(graph: str, member_id: str = "") -> str:
    """Graph snapshot, or one member when ``member_id`` is set."""
    head = f"{STATE_PREFIX}{graph_name(graph)}"
    if not str(member_id or "").strip():
        return head
    return f"{head}:{member_id_text(member_id)}"


def field_map(fields: Mapping[str, Any] | None) -> dict[str, str]:
    """A Redis field map as strings. Bytes are decoded. ``None`` is empty."""
    if fields is None:
        raise RunnerProtocolError("message is not a field map")
    if not isinstance(fields, Mapping):
        raise RunnerProtocolError("message is not a field map")
    out: dict[str, str] = {}
    for key, value in fields.items():
        name = _raw(key)
        if not name:
            raise RunnerProtocolError("empty field name")
        text = "" if value is None else _decode(value)
        if len(text) > MAX_FIELD_CHARS:
            raise RunnerProtocolError(f"{name} is too long", code=ERR_NOT_JSON)
        out[name] = text.strip()
    return out


def require_version(fields: Mapping[str, str]) -> None:
    found = fields.get("v", "")
    if found != PROTOCOL_VERSION:
        raise RunnerProtocolError(
            f"runner protocol v={found!r} is not {PROTOCOL_VERSION}"
        )


def require_reply(fields: Mapping[str, str], correlation_id: str) -> str:
    expected = reply_stream(correlation_id)
    found = fields.get("reply_to", "")
    if found != expected:
        raise RunnerProtocolError(f"reply_to must be {expected}")
    return found


def one_of(what: str, value: str, allowed: Sequence[str], *, code: str = ERR_BAD_MESSAGE) -> str:
    text = value.strip()
    if text not in allowed:
        raise RunnerProtocolError(
            f"{what} {text!r} is not one of {', '.join(allowed)}",
            code=code,
        )
    return text


def command_parts(
    fields: Mapping[str, Any], ops: Sequence[str]
) -> tuple[dict[str, str], str, str, str]:
    """``(field map, op, graph, correlation_id)`` after version and reply checks."""
    data = field_map(fields)
    require_version(data)
    op = one_of("op", data.get("op", ""), ops, code=ERR_UNKNOWN_OP)
    graph = graph_name(data.get("graph", ""))
    correlation_id = correlation_id_text(data.get("correlation_id", ""))
    require_reply(data, correlation_id)
    return data, op, graph, correlation_id


def command_header(op: str, graph: str, correlation_id: str) -> dict[str, str]:
    return {
        "v": PROTOCOL_VERSION,
        "op": op,
        "graph": graph,
        "correlation_id": correlation_id,
        "reply_to": reply_stream(correlation_id),
    }


def canonical_request(fields: Mapping[str, Any]) -> str:
    """Stable body of a request, including every field. Order does not matter.

    A second request with the same correlation id and a different body is
    ``correlation_conflict``. Unknown fields count: they are part of the body
    even when a parser ignores them.
    """
    return json.dumps(field_map(fields), sort_keys=True, separators=(",", ":"))


def emit_fields(fields: Mapping[str, str]) -> dict[str, str]:
    """Copy a built field map, refusing a non-string or an oversized value."""
    out: dict[str, str] = {}
    for key, value in fields.items():
        if not isinstance(value, str):
            raise RunnerProtocolError(f"{key} is not a string field")
        if len(value) > MAX_FIELD_CHARS:
            raise RunnerProtocolError(f"{key} is too long", code=ERR_NOT_JSON)
        out[str(key)] = value
    return out


def json_ready(value: Any, *, _depth: int = 0) -> Any:
    """A JSON value: null, bool, number, string, array, or object of those.

    Tuples become arrays. Object keys must already be strings. Non-finite
    numbers are rejected.
    """
    if _depth > 16:
        raise RunnerProtocolError("value is nested too deep", code=ERR_NOT_JSON)
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise RunnerProtocolError("value is not a finite number", code=ERR_NOT_JSON)
        return value
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise RunnerProtocolError("JSON object keys must be strings", code=ERR_NOT_JSON)
            out[key] = json_ready(item, _depth=_depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [json_ready(item, _depth=_depth + 1) for item in value]
    raise RunnerProtocolError(
        f"value type {type(value).__name__} is not JSON",
        code=ERR_NOT_JSON,
    )


def dumps(value: Any) -> str:
    """Compact JSON with sorted keys. Rejects non-finite numbers."""
    ready = json_ready(value)
    try:
        text = json.dumps(ready, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise RunnerProtocolError(f"value is not JSON ({exc})", code=ERR_NOT_JSON) from exc
    if len(text) > MAX_FIELD_CHARS:
        raise RunnerProtocolError("value is too long", code=ERR_NOT_JSON)
    return text


def fault_detail(text: Any) -> str:
    """One line, at most ``MAX_DETAIL_CHARS``. Longer text is cut."""
    flat = " ".join(str(text or "").split())
    if not flat:
        raise RunnerProtocolError("detail is empty")
    if len(flat) <= MAX_DETAIL_CHARS:
        return flat
    return flat[: MAX_DETAIL_CHARS - 3] + "..."


def note(text: Any) -> str:
    """An optional one-line note. Blank stays blank."""
    if not str(text or "").strip():
        return ""
    return fault_detail(text)


def timestamp_text(value: Any) -> str:
    """Accept an aware ISO-8601 timestamp and keep the caller's spelling."""
    text = _raw(value)
    if not text or len(text) > 40:
        raise RunnerProtocolError(f"timestamp {value!r} is not ISO-8601")
    parsed = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        moment = datetime.fromisoformat(parsed)
    except ValueError:
        raise RunnerProtocolError(f"timestamp {text!r} is not ISO-8601") from None
    if moment.tzinfo is None:
        raise RunnerProtocolError(f"timestamp {text!r} needs a timezone")
    return text


def pid_text(value: Any, *, required: bool) -> str:
    text = _raw(value)
    if not text:
        if required:
            raise RunnerProtocolError("pid is required")
        return ""
    if not _PID.fullmatch(text):
        raise RunnerProtocolError(f"pid {value!r} is not a process id")
    return text


def error_code(value: Any, *, required: bool) -> str:
    text = _raw(value)
    if not text:
        if required:
            raise RunnerProtocolError("error code is required")
        return ""
    if not _CODE.fullmatch(text):
        raise RunnerProtocolError(f"error code {value!r} is not a token")
    return text


def op_token(value: Any, *, required: bool = True) -> str:
    text = _raw(value)
    if not text:
        if required:
            raise RunnerProtocolError("op is required")
        return ""
    if not _OP.fullmatch(text):
        raise RunnerProtocolError(f"op {value!r} is not a token", code=ERR_UNKNOWN_OP)
    return text


def action_name(value: Any) -> str:
    text = _raw(value)
    if not _ACTION.fullmatch(text):
        raise RunnerProtocolError(
            f"action {value!r} is not an action name",
            code=ERR_UNKNOWN_ACTION,
        )
    return text


def finite_number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RunnerProtocolError(f"{what} is not a number")
    number = float(value)
    if not math.isfinite(number):
        raise RunnerProtocolError(f"{what} is not a finite number")
    return number


def optional_number(text: str, what: str) -> float | None:
    if text == "":
        return None
    try:
        number = float(text)
    except ValueError:
        raise RunnerProtocolError(f"{what} is not a number") from None
    if not math.isfinite(number):
        raise RunnerProtocolError(f"{what} is not a finite number")
    return number


def nickname_text(value: Any) -> str:
    flat = " ".join(str(value or "").split())
    if len(flat) > 128:
        raise RunnerProtocolError("nickname is too long")
    return flat


def strict_parameters(values: Mapping[str, Any] | None) -> dict[str, str]:
    """String kvps whose names are env-shaped. ``None`` is an empty map."""
    if values is None:
        return {}
    if not isinstance(values, Mapping):
        raise RunnerProtocolError("parameters is not an object")
    out: dict[str, str] = {}
    for key, value in values.items():
        name = str(key)
        if not _ENV_NAME.fullmatch(name):
            raise RunnerProtocolError(f"parameter name {name!r} is not env-shaped")
        if not isinstance(value, str):
            raise RunnerProtocolError(f"parameter {name} is not a string")
        if len(value) > MAX_PARAMETER_CHARS:
            raise RunnerProtocolError(f"parameter {name} is too long")
        out[name] = value
    return out


def parse_parameters_field(text: str, *, required: bool) -> dict[str, str] | None:
    """``""`` is omitted (``None``). ``{}`` is an empty object.

    ``required`` refuses the omitted form, which is how ``set_parameters``
    tells a cleared map from a command that does not carry parameters.
    """
    if text == "":
        if required:
            raise RunnerProtocolError("parameters are required")
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RunnerProtocolError("parameters is not JSON") from exc
    if not isinstance(data, dict):
        raise RunnerProtocolError("parameters is not an object")
    return strict_parameters(data)


def parameters_field(values: Mapping[str, str] | None) -> str:
    if values is None:
        return ""
    return dumps(strict_parameters(values))


def parse_position(text: str) -> tuple[float, float] | None:
    if text == "":
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RunnerProtocolError("position is not a pair") from exc
    if (
        not isinstance(data, list)
        or len(data) != 2
        or any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in data)
    ):
        raise RunnerProtocolError("position is not a pair of numbers")
    pair = (float(data[0]), float(data[1]))
    if not all(math.isfinite(number) for number in pair):
        raise RunnerProtocolError("position is not a pair of finite numbers")
    return pair


def position_field(position: tuple[float, float] | None) -> str:
    if position is None:
        return ""
    x = finite_number(position[0], "position")
    y = finite_number(position[1], "position")
    return dumps([x, y])


def parse_object(text: str, what: str) -> dict[str, Any]:
    if text == "":
        raise RunnerProtocolError(f"{what} is required", code=ERR_NOT_JSON)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RunnerProtocolError(f"{what} is not JSON", code=ERR_NOT_JSON) from exc
    if not isinstance(data, dict):
        raise RunnerProtocolError(f"{what} is not an object", code=ERR_NOT_JSON)
    ready = json_ready(data)
    if not isinstance(ready, dict):
        raise RunnerProtocolError(f"{what} is not an object", code=ERR_NOT_JSON)
    return ready


def parse_result(text: str) -> Any:
    """``""`` is :data:`ABSENT`. ``null`` is ``None``. Anything else is JSON."""
    if text == "":
        return ABSENT
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RunnerProtocolError("result is not JSON", code=ERR_NOT_JSON) from exc
    return json_ready(data)


def result_field(value: Any) -> str:
    if value is ABSENT:
        return ""
    return dumps(value)


def parse_members(text: str) -> tuple[str, ...]:
    if text == "":
        return ()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RunnerProtocolError("members is not JSON") from exc
    if not isinstance(data, list):
        raise RunnerProtocolError("members is not a list")
    seen: list[str] = []
    for item in data:
        if not isinstance(item, str):
            raise RunnerProtocolError("members must be strings")
        member = member_id_text(item)
        if member in seen:
            raise RunnerProtocolError(f"duplicate member {member}")
        seen.append(member)
    return tuple(seen)


def _decode(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode()
    return str(value)


def _raw(value: Any) -> str:
    return _decode(value).strip() if value is not None else ""


__all__ = [
    "ABSENT",
    "ACTION_MAXLEN",
    "ACTION_OP",
    "ACTION_PREFIX",
    "ACTION_TIMEOUT_SEC",
    "BACKEND_MAXLEN",
    "BACKEND_OPS",
    "BACKEND_STREAM",
    "BACKEND_TIMEOUT_SEC",
    "CONTROL_MAXLEN",
    "CONTROL_OPS",
    "CONTROL_PREFIX",
    "DESIGN_MAXLEN",
    "DESIGN_OPS",
    "DESIGN_PREFIX",
    "ERR_ACTION_FAILED",
    "ERR_ACTION_RESULT",
    "ERR_BACKEND_FAILED",
    "ERR_BAD_ARGS",
    "ERR_BAD_MESSAGE",
    "ERR_CORRELATION_CONFLICT",
    "ERR_INPUT_TAKEN",
    "ERR_KIND_MISMATCH",
    "ERR_MODEL_ERROR",
    "ERR_NOT_JSON",
    "ERR_NOT_RUNNING",
    "ERR_PARAMETERS_DIFFER",
    "ERR_RELOAD_FAILED",
    "ERR_SAVE_FAILED",
    "ERR_TIMEOUT",
    "ERR_UNKNOWN_ACTION",
    "ERR_UNKNOWN_GRAPH",
    "ERR_UNKNOWN_MEMBER",
    "ERR_UNKNOWN_NODE",
    "ERR_UNKNOWN_OP",
    "ERR_UNKNOWN_PIN",
    "EVENT_KINDS",
    "EVENT_MAXLEN",
    "EVENT_PREFIX",
    "ERROR_MAXLEN",
    "ERROR_PREFIX",
    "GRAPH_STATUSES",
    "HEARTBEAT_GRACE_SEC",
    "HEARTBEAT_INTERVAL_SEC",
    "HEARTBEAT_PREFIX",
    "HEARTBEAT_STATUSES",
    "HEARTBEAT_TTL_SEC",
    "IDEMPOTENCY_TTL_SEC",
    "KNOWN_ERROR_CODES",
    "LIFECYCLE_MAXLEN",
    "LIFECYCLE_OPS",
    "LIFECYCLE_STREAM",
    "LIFECYCLE_TIMEOUT_SEC",
    "MAX_DETAIL_CHARS",
    "MAX_FIELD_CHARS",
    "MAX_PARAMETER_CHARS",
    "MEMBER_TYPE",
    "PROTOCOL_VERSION",
    "REDIS_DOWN_LOG",
    "REPLY_PREFIX",
    "REPLY_TTL_SEC",
    "RUNNER_CONSUMER_GROUP",
    "RUNNER_CONSUMER_NAME",
    "RUNNER_LOGGER",
    "RUNNING_FILENAME",
    "RunnerProtocolError",
    "STATE_PREFIX",
    "STOP_GRACE_SEC",
    "SUPERVISOR_CONSUMER_GROUP",
    "TAG_PREFIX",
    "TICK_HZ",
    "action_name",
    "action_stream",
    "block_ms",
    "canonical_request",
    "command_header",
    "command_parts",
    "control_stream",
    "correlation_id_text",
    "design_stream",
    "dumps",
    "emit_fields",
    "error_code",
    "error_stream",
    "event_stream",
    "fault_detail",
    "field_map",
    "finite_number",
    "graph_name",
    "heartbeat_key",
    "json_ready",
    "member_id_text",
    "new_correlation_id",
    "nickname_text",
    "node_name_text",
    "note",
    "one_of",
    "op_token",
    "optional_number",
    "parameters_field",
    "parse_members",
    "parse_object",
    "parse_parameters_field",
    "parse_position",
    "parse_result",
    "pid_text",
    "pin_name",
    "position_field",
    "reply_stream",
    "require_reply",
    "require_version",
    "result_field",
    "runner_log_stem",
    "state_key",
    "strict_parameters",
    "tag_prefix",
    "timestamp_text",
    "timeout_sec",
    "unique_id_text",
    "utc_now",
]
