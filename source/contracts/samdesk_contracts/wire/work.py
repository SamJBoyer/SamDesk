"""WORK orders: a hash per contract, a pub/sub wake-up on the sink.

A WORK source pin does not publish on a global channel. Cabling it to a
WORK sink means: the source posts the contract at ``WORK:<order_id>`` and
PUBLISHes that Redis key on ``WORK:<sink_id>``, where ``sink_id`` is the
graph member id that owns the sink pin.

The hash is an open string map. Common names (repo, ticket, title, model,
instructions, graphtype, …) are conventional, not a frozen wire. A factory
reads the fields it needs when it wakes. Leftover hashes do not start work —
only a PUBLISH does.
"""

from __future__ import annotations

import uuid
from typing import Any, Mapping, Sequence

from samdesk_contracts.wire._fields import (
    bool_field,
    is_true,
    parse_pictures,
    pictures_field,
    require,
    stripped,
    text_field,
)
from samdesk_contracts.wire.factory import DEFAULT_MODEL
from samdesk_contracts.wire.signal import publish_fields

WORK_PREFIX = "WORK:"
WORK_CHANNEL_PREFIX = "WORK:"

# Names a gate usually fills. Extra keys on the hash are kept.
WORK_CONTRACT_FIELDS = (
    "order_id",
    "repo_url",
    "issue",
    "title",
    "model",
    "instructions",
    "graphtype",
    "graph",
    "sink_id",
)

# Optional. The pull request number a fix order is for. TestDispatcher and
# MergeResolver set it. A factory that sees it treats the order as a fix on
# that pull's branch whatever the branch is called; absent, the factory still
# infers a fix from ``ref`` (anything but dev / agents / master / main).
FIXES_PR_FIELD = "fixes_pr"

_BOOL_KEYS = frozenset({"auto_pr"})
_PICTURE_KEYS = frozenset({"pictures"})
_TEXT_KEYS = frozenset({"instructions"})


class WorkUnrouted(ValueError):
    """Dispatch was asked with no WORK sink cabled to the source."""


class WorkUndelivered(WorkUnrouted):
    """The order was posted but nothing was subscribed to the sink's channel.

    PUBLISH reported zero receivers, so no node will ever wake for this order.
    It subclasses ``WorkUnrouted`` so an existing ``except WorkUnrouted`` still
    catches it; a caller that wants a better message catches this one first.

    The ``WORK:<order_id>`` hash is left in place (it is the only record of
    what was lost, and a hash never starts work on its own). ``delivered``
    lists the orders of the same dispatch that did reach a listener, so a
    caller can still claim those.
    """

    def __init__(
        self,
        message: str,
        *,
        order_id: str = "",
        sink_id: str = "",
        delivered: Sequence[str] = (),
    ) -> None:
        super().__init__(message)
        self.order_id = order_id
        self.sink_id = sink_id
        self.delivered = list(delivered)


def new_order_id() -> str:
    return uuid.uuid4().hex


def work_key(order_id: str) -> str:
    text = stripped(order_id)
    if not text:
        raise ValueError("WORK hash requires an order_id")
    return f"{WORK_PREFIX}{text}"


def work_channel(sink_id: str) -> str:
    text = stripped(sink_id)
    if not text:
        raise ValueError("WORK channel requires a sink_id")
    return f"{WORK_CHANNEL_PREFIX}{text}"


def order_id_from_key(key: str) -> str:
    text = stripped(key)
    if not text.startswith(WORK_PREFIX):
        raise ValueError(f"Key {key!r} is not a {WORK_PREFIX}* hash")
    order_id = text[len(WORK_PREFIX) :]
    if not order_id:
        raise ValueError(f"Empty order_id in key {key!r}")
    return order_id


def work_ref_fields(*, key: str) -> dict[str, str]:
    fields = {"key": stripped(key)}
    require("WORK ref", fields, ("key",))
    return fields


def parse_work_ref(fields: Mapping[str, Any]) -> str:
    key = stripped(fields.get("key"))
    if not key:
        raise ValueError("WORK reference requires key")
    return key


def stringify_work(contract: Mapping[str, Any]) -> dict[str, str]:
    """String kvps for a WORK hash. Unknown keys are kept."""
    out: dict[str, str] = {}
    for raw_key, value in contract.items():
        name = str(raw_key)
        if name in _PICTURE_KEYS:
            out[name] = pictures_field(value)
        elif name in _BOOL_KEYS:
            out[name] = bool_field(True if value == "" else value)
        elif name in _TEXT_KEYS:
            out[name] = text_field(value)
        elif value is None:
            out[name] = ""
        else:
            out[name] = stripped(value) if name != "instructions" else text_field(value)
    return out


def dispatch_work(
    redis: Any, sink_id: str, contract: Mapping[str, Any]
) -> str:
    """HSET the contract, then PUBLISH the hash key on the sink's channel.

    Raises ``WorkUndelivered`` when PUBLISH reaches no subscriber: the sink's
    node is not running or is between reconnects, and the order would
    otherwise be reported as sent while nothing listens. The hash stays.
    """
    sink = stripped(sink_id)
    if not sink:
        raise ValueError("WORK dispatch requires a sink_id")
    fields = stringify_work(contract)
    order_id = fields.get("order_id") or new_order_id()
    fields["order_id"] = order_id
    fields["sink_id"] = sink
    if "repo_url" not in fields and fields.get("repo"):
        fields["repo_url"] = fields["repo"]
    if "issue" not in fields and fields.get("ticket"):
        fields["issue"] = fields["ticket"]
    key = work_key(order_id)
    redis.hset(key, mapping=fields)
    receivers = publish_fields(redis, work_channel(sink), work_ref_fields(key=key))
    if receivers < 1:
        raise WorkUndelivered(
            f"nothing is listening on {work_channel(sink)} — order {order_id} "
            "was not delivered",
            order_id=order_id,
            sink_id=sink,
        )
    return order_id


def load_work(redis: Any, key: str) -> dict[str, str]:
    fields = redis.hgetall(key)
    if not fields:
        raise ValueError(f"missing work hash {key}")
    return {str(k): "" if v is None else str(v) for k, v in fields.items()}


def list_work(redis: Any, *, sink_id: str = "") -> list[dict[str, str]]:
    """Hashes matching ``WORK:*``. Optionally only those addressed to ``sink_id``."""
    wanted = stripped(sink_id)
    out: list[dict[str, str]] = []
    for key in redis.scan_iter(match=f"{WORK_PREFIX}*", count=100):
        try:
            fields = load_work(redis, key)
        except ValueError:
            continue
        owner = stripped(fields.get("sink_id"))
        if wanted and owner and owner != wanted:
            continue
        out.append(fields)
    return out


def cloud_order_from_work(fields: Mapping[str, Any]) -> dict[str, Any]:
    """The mapping CursorCloudFactory.launch needs. Extra hash keys are ignored here.

    ``who`` is the model string (it wins over a leftover ``model`` field).
    ``what`` is the repo. ``why`` is the request. ``when`` defaults to
    ``now``. ``where`` is the factory the package was handed to.
    """
    who = stripped(fields.get("who"))
    what = stripped(fields.get("what"))
    why = text_field(fields.get("why")) if stripped(fields.get("why")) else ""
    repo = what or stripped(fields.get("repo_url") or fields.get("repo"))
    instructions = why or text_field(fields.get("instructions"))
    model = who or stripped(fields.get("model")) or DEFAULT_MODEL
    parsed = {
        "order_id": stripped(fields.get("order_id")),
        "repo_url": repo,
        "ref": stripped(fields.get("ref")),
        "title": stripped(fields.get("title")),
        "instructions": instructions,
        "model": model,
        "auto_pr": is_true(fields.get("auto_pr", True)),
        "pictures": parse_pictures(fields.get("pictures")),
        "issue": stripped(fields.get("issue") or fields.get("ticket")),
        "graphtype": stripped(fields.get("graphtype")),
        "graph": stripped(fields.get("graph")),
        FIXES_PR_FIELD: stripped(fields.get(FIXES_PR_FIELD)).lstrip("#"),
        "who": who or model,
        "what": repo,
        "when": stripped(fields.get("when")) or "now",
        "where": stripped(fields.get("where") or fields.get("graphtype")),
        "why": why or instructions,
    }
    require("WORK", parsed, ("order_id", "repo_url", "title", "instructions"))
    return parsed


def dispatch_to_connected_sinks(
    redis: Any,
    source_node_tag: str,
    contract: Mapping[str, Any],
    *,
    pin: str = "whatwhy",
) -> list[str]:
    """Post one WORK hash per cabled sink and publish each Redis reference."""
    from samdesk_contracts.cables import (
        connected_addressed_sinks,
        current_graph_name,
        member_id_from_node,
    )

    sinks = connected_addressed_sinks(source_node_tag, pin)
    if not sinks:
        raise WorkUnrouted(f"no {pin.upper()} sink connected")
    source_id = member_id_from_node(source_node_tag)
    graph = current_graph_name()
    order_ids: list[str] = []
    missed: list[WorkUndelivered] = []
    for sink in sinks:
        payload = dict(contract)
        payload.setdefault("graphtype", sink.get("graphtype") or "")
        payload.setdefault("graph", graph)
        payload["source_id"] = source_id
        payload["order_id"] = new_order_id()
        try:
            order_ids.append(dispatch_work(redis, sink["sink_id"], payload))
        except WorkUndelivered as exc:
            # Keep going: one dead sink must not strand the others.
            missed.append(exc)
    if missed:
        first = missed[0]
        raise WorkUndelivered(
            f"{len(missed)} of {len(sinks)} {pin.upper()} sink(s) have no listener "
            f"({', '.join(m.sink_id for m in missed)})",
            order_id=first.order_id,
            sink_id=first.sink_id,
            delivered=order_ids,
        )
    return order_ids
