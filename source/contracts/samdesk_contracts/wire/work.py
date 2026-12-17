"""WORK orders: a hash per contract, a pub/sub wake-up on the input.

A WORK output pin does not publish on a global channel. Cabling it to a
WORK input means: the output posts the contract at ``WORK:<order_id>`` and
PUBLISHes that Redis key on ``WORK:<input_id>``, where ``input_id`` is the
graph member id that owns the input pin.

The hash is an open string map. Common names (repo, ticket, title, model,
instructions, graphtype, …) are conventional, not a frozen wire. A factory
reads the fields it needs when it wakes. Leftover hashes do not start work —
only a PUBLISH does.
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Callable, Collection, Mapping, Optional, Sequence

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
    "input_id",
    "created",
)

# When the order was first posted: epoch seconds with milliseconds, stamped by
# ``dispatch_work`` and kept when an order is forwarded. A hash written before
# this field has none and reads as the oldest (``created_at`` returns 0.0).
CREATED_FIELD = "created"

# How long a settled order's WORK hash is kept (seconds). ``publish_finished``
# sets it on the hash of an order that reached a terminal status. The hash is
# the only record of which issue an order was for once the live run is gone
# (``claims.issue_claims`` reads it), so the window is long: it bounds Redis
# without freeing the ticket of a pull request that is still open. An
# unsettled order never expires.
SETTLED_WORK_TTL_SEC = 30 * 24 * 3600

# Optional. The pull request number a fix order is for. MergeResolver sets it.
# A factory that sees it treats the order as a fix on
# that pull's branch whatever the branch is called; absent, the factory still
# infers a fix from ``ref`` (anything but dev / agents / master / main).
FIXES_PR_FIELD = "fixes_pr"

# Set on the WORK hash by a stage that holds the order for a WHEN (TaskStage);
# its value is ``holder_id(graph, member_id)``. A held order is in hand however
# long it waits, but only while its holder still exists: ``claims.issue_claims``
# checks ``RUNNER:MEMBER:<holder>`` or ``RUNNER:KEPT:<holder>``, so a mark left
# by a deleted member, graph or expired keep stops claiming by itself. The stage
# clears it when it sends or replaces the order. Never part of a forwarded package.
HELD_BY_FIELD = "held_by"


def holder_id(graph: str, member_id: str) -> str:
    """The ``held_by`` value: ``<graph>:<member_id>`` (neither contains ``:``)."""
    return f"{graph}:{member_id}"


def release_holds(redis: Any, graph: str, member_id: str = "") -> int:
    """Clear ``held_by`` on every WORK hash held by that member, or by any member of ``graph``."""
    exact = holder_id(graph, member_id) if member_id else ""
    prefix = f"{graph}:"
    cleared = 0
    for key in redis.scan_iter(match=f"{WORK_PREFIX}*", count=100):
        holder = str(redis.hget(key, HELD_BY_FIELD) or "")
        if holder and (holder == exact if exact else holder.startswith(prefix)):
            redis.hdel(key, HELD_BY_FIELD)
            cleared += 1
    return cleared

_BOOL_KEYS = frozenset({"auto_pr"})
_PICTURE_KEYS = frozenset({"pictures"})
_TEXT_KEYS = frozenset({"instructions"})


class WorkUnrouted(ValueError):
    """Dispatch was asked with no WORK input cabled to the output."""


class WorkUndelivered(WorkUnrouted):
    """The order was posted but nothing was subscribed to the input's channel.

    PUBLISH reported zero receivers, so no node will ever wake for this order.
    It subclasses ``WorkUnrouted`` so an existing ``except WorkUnrouted`` still
    catches it; a caller that wants a better message catches this one first.

    The ``WORK:<order_id>`` hash is left in place (it is the only record of
    what was lost, and a hash never starts work on its own). ``delivered``
    lists the orders of the same dispatch that did reach a listener, so a
    caller can still claim those. ``delivered_inputs`` and ``missed_inputs``
    name the sink input ids that did and did not take their order, so a
    caller can retry only the missed ones (``dispatch_to_inputs(only=...)``).
    """

    def __init__(
        self,
        message: str,
        *,
        order_id: str = "",
        input_id: str = "",
        delivered: Sequence[str] = (),
        delivered_inputs: Sequence[str] = (),
        missed_inputs: Sequence[str] = (),
    ) -> None:
        super().__init__(message)
        self.order_id = order_id
        self.input_id = input_id
        self.delivered = list(delivered)
        self.delivered_inputs = list(delivered_inputs)
        self.missed_inputs = list(missed_inputs)


def new_order_id() -> str:
    return uuid.uuid4().hex


def work_key(order_id: str) -> str:
    text = stripped(order_id)
    if not text:
        raise ValueError("WORK hash requires an order_id")
    return f"{WORK_PREFIX}{text}"


def work_channel(input_id: str) -> str:
    text = stripped(input_id)
    if not text:
        raise ValueError("WORK channel requires an input_id")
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
    redis: Any, input_id: str, contract: Mapping[str, Any]
) -> str:
    """HSET the contract, then PUBLISH the hash key on the input's channel.

    Raises ``WorkUndelivered`` when PUBLISH reaches no subscriber: the input's
    node is not running or is between reconnects, and the order would
    otherwise be reported as sent while nothing listens. The hash stays.
    """
    input = stripped(input_id)
    if not input:
        raise ValueError("WORK dispatch requires an input_id")
    fields = stringify_work(contract)
    order_id = fields.get("order_id") or new_order_id()
    fields["order_id"] = order_id
    fields["input_id"] = input
    if not fields.get(CREATED_FIELD):
        fields[CREATED_FIELD] = f"{time.time():.3f}"
    if "repo_url" not in fields and fields.get("repo"):
        fields["repo_url"] = fields["repo"]
    if "issue" not in fields and fields.get("ticket"):
        fields["issue"] = fields["ticket"]
    key = work_key(order_id)
    redis.hset(key, mapping=fields)
    receivers = publish_fields(redis, work_channel(input), work_ref_fields(key=key))
    if receivers < 1:
        raise WorkUndelivered(
            f"nothing is listening on {work_channel(input)} — order {order_id} "
            "was not delivered",
            order_id=order_id,
            input_id=input,
        )
    return order_id


def dispatch_to_inputs(
    redis: Any,
    inputs: Sequence[Mapping[str, str]],
    contract: Mapping[str, Any],
    *,
    output_id: str,
    graph: str = "",
    pin: str = "work_order",
    only: Optional[Collection[str]] = None,
) -> list[str]:
    """Post ``contract`` to every addressed input of one output, one order each.

    ``only`` limits the post to those sink input ids (a retry of the inputs
    that missed). ``None`` addresses every input.

    ``inputs`` are ``{"input_id", "graphtype"}`` maps in cable order (the
    sink member id and its node name). Each order gets ``graphtype`` and
    ``graph`` when the contract has none, this ``output_id``, and a fresh
    ``order_id``. The canvas (``samdesk_ui.cables.dispatch_to_connected_inputs``)
    and a graph runner's headless bus both send through here, so the two
    stamp the same fields.

    Raises ``WorkUnrouted`` with no input. When some inputs have no listener
    the rest are still sent, then ``WorkUndelivered`` names the missed ones
    and lists the delivered order ids.
    """
    if only is not None:
        inputs = [target for target in inputs if target["input_id"] in only]
    if not inputs:
        raise WorkUnrouted(f"no {pin.upper()} input connected")
    order_ids: list[str] = []
    taken: list[str] = []
    missed: list[WorkUndelivered] = []
    for target in inputs:
        payload = dict(contract)
        payload.setdefault("graphtype", target.get("graphtype") or "")
        payload.setdefault("graph", graph)
        payload["output_id"] = output_id
        payload["order_id"] = new_order_id()
        try:
            order_ids.append(dispatch_work(redis, target["input_id"], payload))
            taken.append(target["input_id"])
        except WorkUndelivered as exc:
            # Keep going: one dead input must not strand the others.
            missed.append(exc)
    if missed:
        first = missed[0]
        raise WorkUndelivered(
            f"{len(missed)} of {len(inputs)} {pin.upper()} input(s) have no listener "
            f"({', '.join(m.input_id for m in missed)})",
            order_id=first.order_id,
            input_id=first.input_id,
            delivered=order_ids,
            delivered_inputs=taken,
            missed_inputs=[m.input_id for m in missed],
        )
    return order_ids


def forward_inputs(
    inputs: Sequence[Mapping[str, str]], *, sender: str
) -> list[dict[str, str]]:
    """The inputs a forward may address: named ones, never the sender itself.

    A forward back to its own input would arrive again and be forwarded again.
    """
    me = stripped(sender)
    kept: list[dict[str, str]] = []
    for target in inputs:
        input_id = stripped(target.get("input_id"))
        if input_id and input_id != me:
            kept.append({"input_id": input_id, "graphtype": str(target.get("graphtype") or "")})
    return kept


def forward_payloads(
    fields: Mapping[str, Any], inputs: Sequence[Mapping[str, str]]
) -> list[tuple[str, dict[str, Any]]]:
    """One payload per input for an order that is passed on, not made here.

    The first keeps the order's ``order_id`` (claims and factory runs follow
    it); further inputs get a fresh one when dispatched. ``where`` and
    ``graphtype`` become the destination's node name when it has one, and the
    old ``input_id`` is dropped (``dispatch_work`` sets the new one). Nothing
    else is stamped: no ``output_id`` or ``graph`` of the forwarder.
    """
    routed: list[tuple[str, dict[str, Any]]] = []
    for index, target in enumerate(inputs):
        payload = {key: value for key, value in dict(fields).items() if key != "input_id"}
        place = str(target.get("graphtype") or "").strip()
        if place:
            payload["where"] = place
            payload["graphtype"] = place
        if index:
            payload.pop("order_id", None)
        routed.append((str(target["input_id"]), payload))
    return routed


def forward_to_inputs(
    redis: Any,
    inputs: Sequence[Mapping[str, str]],
    fields: Mapping[str, Any],
    *,
    sender: str,
    pin: str = "task",
    payloads: Optional[Callable[..., Any]] = None,
) -> list[str]:
    """Pass an order on to every addressed input of one output.

    What Task Stage and Switch do with an order that arrived on their
    addressing input: the WORK hash keeps its identity (``forward_payloads``),
    unlike :func:`dispatch_to_inputs`, which makes a new order per input. The
    canvas (``samdesk_ui.cables.forward_to_connected_inputs``) and a graph
    runner's headless bus both forward through here.

    ``payloads`` replaces :func:`forward_payloads` (a view routes it through
    its own module). Raises ``WorkUnrouted`` with no input other than the
    sender. When some inputs have no listener the rest are still sent, then
    ``WorkUndelivered`` reads ``not listening — <ids> missed order <id>`` and
    lists the delivered order ids.
    """
    targets = forward_inputs(inputs, sender=sender)
    if not targets:
        raise WorkUnrouted(f"no {pin.upper()} input connected")
    build = payloads if payloads is not None else forward_payloads
    order_ids: list[str] = []
    missed: list[WorkUndelivered] = []
    for input_id, payload in build(fields, targets):
        try:
            order_ids.append(dispatch_work(redis, input_id, payload))
        except WorkUndelivered as exc:
            # One dead input must not strand the others.
            missed.append(exc)
    if missed:
        first = missed[0]
        order = stripped(fields.get("order_id")) or "order"
        raise WorkUndelivered(
            f"not listening — {', '.join(m.input_id for m in missed)} missed order {order}",
            order_id=first.order_id,
            input_id=first.input_id,
            delivered=order_ids,
        )
    return order_ids


def load_work(redis: Any, key: str) -> dict[str, str]:
    fields = redis.hgetall(key)
    if not fields:
        raise ValueError(f"missing work hash {key}")
    return {str(k): "" if v is None else str(v) for k, v in fields.items()}


def list_work(redis: Any, *, input_id: str = "") -> list[dict[str, str]]:
    """Hashes matching ``WORK:*``. Optionally only those addressed to ``input_id``."""
    wanted = stripped(input_id)
    out: list[dict[str, str]] = []
    for key in redis.scan_iter(match=f"{WORK_PREFIX}*", count=100):
        try:
            fields = load_work(redis, key)
        except ValueError:
            continue
        owner = stripped(fields.get("input_id"))
        if wanted and owner and owner != wanted:
            continue
        out.append(fields)
    return out


def created_at(fields: Mapping[str, Any]) -> float:
    """When the order was posted (epoch seconds), ``0.0`` when unknown."""
    try:
        return float(stripped(fields.get(CREATED_FIELD)) or 0.0)
    except ValueError:
        return 0.0


def expire_settled_work(redis: Any, order_id: str) -> None:
    """Start the keep-for window of a settled order's WORK hash. Best effort.

    A no-op when the hash is already gone. Never raises: the outcome is written
    first, and a missed expiry only leaves the hash until the next settlement
    write for the order.
    """
    try:
        redis.expire(work_key(order_id), SETTLED_WORK_TTL_SEC)
    except Exception:  # noqa: BLE001 - housekeeping must not undo a settlement
        pass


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
