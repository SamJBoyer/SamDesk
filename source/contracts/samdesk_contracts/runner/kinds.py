"""Cable kinds on the headless bus, and the wire keys that bus does not replace.

``PIN_KINDS`` is the one list. ``samdesk_ui.cables`` imports it. Legacy spellings
(``where``, ``whatwhy``, ``gh``, …) still load; new links use the live names.
``WORK:`` / ``CLOUDRUN:`` / the other factory keys are re-exported, not redefined.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Collection, Mapping, Sequence

from samdesk_contracts.folders import is_folder_name
from samdesk_contracts.runner.protocol import (
    ERR_BAD_MESSAGE,
    RunnerProtocolError,
    json_ready,
    pin_name,
)
from samdesk_contracts.wire.cloud import (
    CLOUDFINISHED_STREAM,
    CLOUDRUN_PREFIX,
    CLOUDSETTLED_PREFIX,
    CLOUDSETTLED_SEQ,
)
from samdesk_contracts.wire.factory import STATUS_QUEUED, STATUS_RUNNING
from samdesk_contracts.wire.remote import (
    CLOUDMACHINES_KEY,
    CLOUDQUEUE_PREFIX,
    CLOUDTARGET_PREFIX,
    REMOTERUN_PREFIX,
)
from samdesk_contracts.wire.work import WORK_CHANNEL_PREFIX, WORK_PREFIX
from samdesk_contracts.wire._fields import is_true

# Live kinds, in the same order the canvas has always listed them.
PIN_KINDS = (
    "signal",
    "color",
    "gate",
    "work",
    "why",
    "work_order",
    "task",
    "model",
    "repo",
    "target",
    "command",
    "folder",
    "json",
    "when",
)

# Addressing cables name an input. They do not carry a live value.
ADDRESSING_KINDS = frozenset({"work", "why", "work_order", "task"})

# Kind spellings ``GraphModel`` rewrites while loading. ``why`` stays a kind.
KIND_ALIAS = {
    "wildcard": "when",
    "poll": "when",
    "git": "repo",
    "gh": "repo",
    "whatwhy": "work_order",
    "where": "task",
}

# Saved pin names that seat on the pin that replaced them. Exact names win
# when the model still declares them; this map is the fallback, matching
# ``samdesk_canvas.board.cables`` and the MCP workspace.
SEAT_ON = {
    "why": "work_order",
    "whatwhy": "work_order",
    "where": "task",
    "wildcard": "when",
    "poll": "when",
    "git": "repo",
    "gh": "repo",
}

BUS_VALUE = "value"
BUS_WHEN = "when"
BUS_ADDRESS = "address"
BUS_JSON = "json"

# How a live kind moves inside one runner. None of these are Redis streams.
KIND_BUS = {
    "signal": BUS_VALUE,
    "color": BUS_VALUE,
    "gate": BUS_VALUE,
    "model": BUS_VALUE,
    "repo": BUS_VALUE,
    "target": BUS_VALUE,
    "command": BUS_VALUE,
    "folder": BUS_VALUE,
    "when": BUS_WHEN,
    "work": BUS_ADDRESS,
    "why": BUS_ADDRESS,
    "work_order": BUS_ADDRESS,
    "task": BUS_ADDRESS,
    "json": BUS_JSON,
}

_VALUE_STRINGS = frozenset({"model", "repo", "target", "command", "folder"})
_OPEN_RUN = frozenset({STATUS_QUEUED, STATUS_RUNNING})


@dataclass(frozen=True)
class UnchangedKey:
    """A Redis key this protocol does not rename, wrap, or replace."""

    name: str
    key: str
    redis_type: str
    role: str


# Built from the wire modules so a copied string cannot drift.
UNCHANGED_WIRE = (
    UnchangedKey("WORK", WORK_PREFIX, "hash", "order body; an addressing cable still HSETs this"),
    UnchangedKey(
        "WORK channel",
        WORK_CHANNEL_PREFIX,
        "pubsub",
        "the wake-up. Commands and events are streams; this pub/sub stays",
    ),
    UnchangedKey("CLOUDFINISHED", CLOUDFINISHED_STREAM, "stream", "factory failure and cancel"),
    UnchangedKey("CLOUDRUN", CLOUDRUN_PREFIX, "hash", "live cloud-agent run"),
    UnchangedKey("CLOUDSETTLED", CLOUDSETTLED_PREFIX, "hash", "settled cloud run"),
    UnchangedKey("CLOUDSETTLED_SEQ", CLOUDSETTLED_SEQ, "string", "settled-run sequence"),
    UnchangedKey("REMOTERUN", REMOTERUN_PREFIX, "hash", "live remote-agent run"),
    UnchangedKey("CLOUDMACHINES", CLOUDMACHINES_KEY, "hash", "connected personal machines"),
    UnchangedKey("CLOUDTARGET", CLOUDTARGET_PREFIX, "hash", "selected machine for one member"),
    UnchangedKey("CLOUDQUEUE", CLOUDQUEUE_PREFIX, "list", "orders waiting on one member"),
)


def canonical_kind(kind: str) -> str:
    """Live kind. Legacy spellings map forward; anything else is refused."""
    text = str(kind or "").strip()
    text = KIND_ALIAS.get(text, text)
    if text not in PIN_KINDS:
        raise RunnerProtocolError(f"unknown cable kind {kind!r}", code=ERR_BAD_MESSAGE)
    return text


def canonical_pin_name(name: str) -> str:
    """Pin name after the seat map, whether or not a model declares it.

    ``upper`` stays ``upper``. ``where`` becomes ``task``. This is the rewrite
    the tracked-graph check and the MCP workspace use. Wiring a live model
    uses :func:`seat_pin_name`, which keeps a name the model still declares.
    """
    text = str(name or "").strip()
    return SEAT_ON.get(text, text)


def seat_pin_name(name: str, declared: Collection[str]) -> str | None:
    """The pin a saved end lands on, or ``None`` when this model has neither name.

    A declared exact name wins, then the seat map. That is the canvas rule:
    the old tag is used when it still exists.
    """
    pin = pin_name(name)
    names = {str(item) for item in declared}
    if pin in names:
        return pin
    mapped = SEAT_ON.get(pin)
    if mapped and mapped in names:
        return mapped
    return None


def bus_class(kind: str) -> str:
    """``value``, ``when``, ``address``, or ``json``. Legacy kinds map first."""
    return KIND_BUS[canonical_kind(kind)]


def kinds_compatible(src: str, dst: str) -> bool:
    """Both ends are the same live kind.

    Legacy spellings are not compatible until :func:`canonical_kind` rewrites
    them, matching ``samdesk_ui.cables.kinds_compatible``.
    """
    return src in PIN_KINDS and src == dst


def check_bus_value(kind: str, value: Any) -> Any:
    """The value a value or json cable may carry, normalized.

    Signal and gate are finite numbers (a gate is not a WHEN). Color is three
    finite numbers. String cables are strings; a folder cable is a grant name
    or empty, never a path. JSON is one packet: ``event``, ``delivery``, ``body``.
    """
    live = canonical_kind(kind)
    family = KIND_BUS[live]
    if family == BUS_WHEN or family == BUS_ADDRESS:
        raise RunnerProtocolError(f"{live} does not carry a value", code=ERR_BAD_MESSAGE)
    if family == BUS_JSON:
        return _json_packet(value)
    if live in {"signal", "gate"}:
        return _finite(value, live)
    if live == "color":
        return _color(value)
    if live in _VALUE_STRINGS:
        return _string_value(live, value)
    raise RunnerProtocolError(f"{live} does not carry a value", code=ERR_BAD_MESSAGE)


def address_payload(fields: Mapping[str, Any]) -> dict[str, Any]:
    """A flat WORK-shaped map. The bus still hands it to ``dispatch_work``.

    Values are strings, numbers, bools, or a list of strings (pictures).
    Nested objects are not a work field.
    """
    if not isinstance(fields, Mapping):
        raise RunnerProtocolError("address fields are not an object")
    out: dict[str, Any] = {}
    for key, value in fields.items():
        name = str(key).strip()
        if not name:
            raise RunnerProtocolError("address field name is empty")
        out[name] = _wire_scalar(value, name)
    return out


def run_is_open(fields: Mapping[str, Any]) -> bool:
    """A ``CLOUDRUN`` / ``REMOTERUN`` hash that is still billing.

    ``queued`` and ``running`` are open. ``cancel_pending`` stays open whatever
    the status word says: the hash is still waiting on a cancel.
    """
    status = str(fields.get("status") or "").strip()
    if status in _OPEN_RUN:
        return True
    return is_true(fields.get("cancel_pending", ""))


def factory_member_unsettled(
    *,
    member_id: str,
    graph: str,
    queue: Sequence[Any],
    runs: Sequence[Mapping[str, Any]],
    work_by_order: Mapping[str, Mapping[str, Any]],
) -> bool:
    """Whether a dead runner's back-end for this member must be kept.

    Used when a runner dies without an explicit ``stop``. An explicit graph
    stop does not call this: that stop ends the member's back-ends too.
    Reload keeps every back-end and does not call this either.

    The queue is the contents of ``CLOUDQUEUE:<member_id>`` (a list). A run
    counts only when its ``WORK:<order_id>`` hash names this ``input_id`` and,
    if that hash has a graph, this graph. A run whose work hash is gone does
    not keep this member: it cannot be shown to belong here.
    """
    if any(str(item or "").strip() for item in queue):
        return True
    for run in runs:
        if not run_is_open(run):
            continue
        order_id = str(run.get("order_id") or "").strip()
        work = work_by_order.get(order_id)
        if not work:
            continue
        if str(work.get("input_id") or "").strip() != member_id:
            continue
        work_graph = str(work.get("graph") or "").strip()
        if work_graph and work_graph != graph:
            continue
        return True
    return False


def _json_packet(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise RunnerProtocolError("json packet is not an object", code=ERR_BAD_MESSAGE)
    event = str(value.get("event") or "").strip()
    delivery = str(value.get("delivery") or "").strip()
    body = value.get("body")
    if not event or not delivery:
        raise RunnerProtocolError("json packet needs event and delivery")
    if not isinstance(body, Mapping):
        raise RunnerProtocolError("json packet body is not an object")
    ready = json_ready(dict(body))
    if not isinstance(ready, dict):
        raise RunnerProtocolError("json packet body is not an object")
    return {"event": event, "delivery": delivery, "body": ready}


def _finite(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RunnerProtocolError(f"{what} value is not a number")
    number = float(value)
    if not math.isfinite(number):
        raise RunnerProtocolError(f"{what} value is not finite")
    return number


def _color(value: Any) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise RunnerProtocolError("color value is not three numbers")
    return [_finite(item, "color") for item in value]


def _string_value(kind: str, value: Any) -> str:
    if not isinstance(value, str):
        raise RunnerProtocolError(f"{kind} value is not a string")
    text = value.strip()
    if kind == "folder" and text and not is_folder_name(text):
        raise RunnerProtocolError(
            "folder cable carries a grant name, not a path",
            code=ERR_BAD_MESSAGE,
        )
    return text


def _wire_scalar(value: Any, name: str) -> Any:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise RunnerProtocolError(f"address field {name} is not finite")
        return value
    if isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
        return list(value)
    raise RunnerProtocolError(f"address field {name} is not a wire value")


__all__ = [
    "ADDRESSING_KINDS",
    "BUS_ADDRESS",
    "BUS_JSON",
    "BUS_VALUE",
    "BUS_WHEN",
    "KIND_ALIAS",
    "KIND_BUS",
    "PIN_KINDS",
    "SEAT_ON",
    "UNCHANGED_WIRE",
    "UnchangedKey",
    "address_payload",
    "bus_class",
    "canonical_kind",
    "canonical_pin_name",
    "check_bus_value",
    "factory_member_unsettled",
    "kinds_compatible",
    "run_is_open",
    "seat_pin_name",
]
