"""Graph runners: the protocol (version 1), the node-model contract, and cable kinds.

``source/contracts/redis/runner.md`` is the design record. Three modules:

- ``protocol``: keys, request / reply, snapshots, events, heartbeat, validation.
- ``model``: :class:`NodeModel`, :class:`ModelContext`, :class:`ModelSpec`.
- ``kinds``: the one list of cable kinds and their headless bus classes.

Pure: no Dear PyGui and no Redis client, so a runner, the Supervisor, the
canvas, and headless tests all import it.
"""

from samdesk_contracts.runner import kinds, model, protocol
from samdesk_contracts.runner.kinds import (
    ADDRESSING_KINDS,
    BUS_CLASS,
    CABLE_KINDS,
    LEGACY_KINDS,
    bus_class,
    canonical_kind,
    kinds_compatible,
)
from samdesk_contracts.runner.model import (
    MAX_TICK_HZ,
    ModelContext,
    ModelPort,
    ModelSpec,
    NodeModel,
    check_model_class,
)
from samdesk_contracts.runner.protocol import (
    VERSION,
    Event,
    GraphSnapshot,
    Heartbeat,
    MemberSnapshot,
    ProtocolError,
    Reply,
    Request,
    parse_event,
    parse_graph_snapshot,
    parse_heartbeat,
    parse_member_snapshot,
    parse_reply,
    parse_request,
)

__all__ = [
    "ADDRESSING_KINDS",
    "BUS_CLASS",
    "CABLE_KINDS",
    "Event",
    "GraphSnapshot",
    "Heartbeat",
    "LEGACY_KINDS",
    "MAX_TICK_HZ",
    "MemberSnapshot",
    "ModelContext",
    "ModelPort",
    "ModelSpec",
    "NodeModel",
    "ProtocolError",
    "Reply",
    "Request",
    "VERSION",
    "bus_class",
    "canonical_kind",
    "check_model_class",
    "kinds",
    "kinds_compatible",
    "model",
    "parse_event",
    "parse_graph_snapshot",
    "parse_heartbeat",
    "parse_member_snapshot",
    "parse_reply",
    "parse_request",
    "protocol",
]
