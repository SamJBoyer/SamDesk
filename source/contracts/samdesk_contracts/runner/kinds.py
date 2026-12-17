"""Cable kinds, and how each one travels on a runner's headless bus.

This is the one list of cable kinds. ``samdesk_ui.cables.PIN_KINDS`` is this
tuple, so the canvas and a graph runner cannot disagree about which kinds
exist or which may meet. Colors and pin shapes stay in ``samdesk_ui`` and
``samdesk_contracts.chrome``: a runner draws nothing.

Every kind belongs to one bus class (see ``source/contracts/redis/runner.md``,
"Cables on the headless bus"):

``value``
    The output holds its latest value. Every cabled input reads it. A changed
    write calls ``on_value(pin, value)`` on each sink, and so does a new cable
    (with the current value) and a cut cable (with ``None``).
``when``
    A discrete event. Emitting calls ``on_when(pin)`` on each sink at once.
    A WHEN output feeds only a WHEN input.
``packet``
    One JSON packet (``event``, ``delivery``, ``body``). A delivery calls
    ``on_value(pin, packet)`` on each sink with its own copy. The latest
    packet stays readable; a new cable does not replay it.
``address``
    No value. The cable names the sink member. Sending posts a ``WORK:<order_id>``
    hash and PUBLISHes it on ``WORK:<sink member_id>`` through
    ``samdesk_contracts.wire.work``, unchanged.

Pure: no Dear PyGui, no Redis.
"""

from __future__ import annotations

from typing import Any, Mapping

CABLE_KINDS: tuple[str, ...] = (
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

BUS_VALUE = "value"
BUS_WHEN = "when"
BUS_PACKET = "packet"
BUS_ADDRESS = "address"
BUS_CLASSES = (BUS_VALUE, BUS_WHEN, BUS_PACKET, BUS_ADDRESS)

BUS_CLASS: Mapping[str, str] = {
    "signal": BUS_VALUE,
    "color": BUS_VALUE,
    "gate": BUS_VALUE,
    "model": BUS_VALUE,
    "repo": BUS_VALUE,
    "target": BUS_VALUE,
    "command": BUS_VALUE,
    "folder": BUS_VALUE,
    "json": BUS_PACKET,
    "when": BUS_WHEN,
    "work": BUS_ADDRESS,
    "why": BUS_ADDRESS,
    "work_order": BUS_ADDRESS,
    "task": BUS_ADDRESS,
}

# Addressing cables name an input. They do not carry a live value.
ADDRESSING_KINDS = frozenset(k for k, c in BUS_CLASS.items() if c == BUS_ADDRESS)

# Kinds a saved graph may still carry. Graph load seats them on the live kind.
# ``samdesk_canvas.board.graph_model`` applies the same rewrite today; the
# runner's graph loader (wave 2) uses this table.
LEGACY_KINDS: Mapping[str, str] = {
    "wildcard": "when",
    "poll": "when",
    "git": "repo",
    "gh": "repo",
    "whatwhy": "work_order",
    "where": "task",
}


def canonical_kind(kind: Any) -> str:
    """The live kind for a saved kind name. Raises ``ValueError`` for an unknown one."""
    text = str(kind or "").strip()
    text = LEGACY_KINDS.get(text, text)
    if text not in CABLE_KINDS:
        raise ValueError(f"unknown cable kind {kind!r}")
    return text


def bus_class(kind: str) -> str:
    """``value``, ``when``, ``packet``, or ``address`` for a live kind."""
    try:
        return BUS_CLASS[kind]
    except KeyError:
        raise ValueError(f"unknown cable kind {kind!r}") from None


def kinds_compatible(src_kind: Any, dst_kind: Any) -> bool:
    """A cable joins an output and an input of the same known kind."""
    return src_kind in CABLE_KINDS and src_kind == dst_kind
