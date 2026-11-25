"""Cable kinds for the canvas and the headless runner, one list.

``samdesk_ui.cables`` draws these kinds. The runner delivers them. Both import
this module, so a new kind is added here and the two buses cannot disagree.

A kind is one of three bus classes:

- **value** — the output's latest value; every cabled input reads it.
- **when** — a pulse with no payload; every cabled input is called.
- **address** — not a value. The output posts a ``WORK`` hash and publishes it
  on the input member's existing channel. ``WORK:`` / ``CLOUDRUN`` /
  ``REMOTERUN`` do not change.

Saved graphs keep their old kind strings. ``canonical_kind`` rewrites those
strings the same way graph load does. Pin *names* are a separate map: a saved
end named ``why`` can sit on a ``work_order`` pin, while kind ``why`` is still
a live kind.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from samdesk_contracts.folders import is_folder_name
from samdesk_contracts.runner.errors import ProtocolError
from samdesk_contracts.wire.work import work_channel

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

# Latest value, kept on the bus. ``when`` is not in this set: a pulse is not a value.
VALUE_KINDS = frozenset(
    {
        "signal",
        "color",
        "gate",
        "model",
        "repo",
        "target",
        "command",
        "folder",
        "json",
    }
)

# Discrete call. Emitting invokes the input; nothing is stored.
PULSE_KINDS = frozenset({"when"})

# Addressing. Delivery is ``dispatch_work`` on ``WORK:<input member id>``.
ADDRESSING_KINDS = frozenset({"work", "why", "work_order", "task"})

_STRING_KINDS = frozenset({"model", "repo", "target", "command", "folder"})

# Saved connection ``kind`` values. Applied on load and on a design connect.
# Kind ``why`` is absent on purpose: it is still a live kind.
LEGACY_KINDS = {
    "wildcard": "when",
    "poll": "when",
    "git": "repo",
    "gh": "repo",
    "whatwhy": "work_order",
    "where": "task",
}

# Saved pin names, used only when the model (or the hosted node) has no pin
# by the old name. Kind ``why`` stays ``why``; the pin that used to be named
# ``why`` is now ``work_order``.
LEGACY_PIN_NAMES = {
    "why": "work_order",
    "whatwhy": "work_order",
    "where": "task",
    "wildcard": "when",
    "poll": "when",
    "git": "repo",
    "gh": "repo",
}


def canonical_kind(kind: Any) -> str:
    """Live kind for a saved or commanded kind. Unknown kinds raise."""
    text = str(kind or "").strip()
    text = LEGACY_KINDS.get(text, text)
    if text not in PIN_KINDS:
        raise ProtocolError(f"unknown cable kind {text!r}")
    return text


def kinds_compatible(src_meta: Mapping[str, Any], dst_meta: Mapping[str, Any]) -> bool:
    """True when both ends name the same live kind.

    Legacy spellings are not compatible until ``canonical_kind`` rewrites them.
    A ``gh`` end does not patch a ``repo`` end; graph load rewrites the saved
    kind first.
    """
    src = src_meta.get("kind") if isinstance(src_meta, Mapping) else None
    dst = dst_meta.get("kind") if isinstance(dst_meta, Mapping) else None
    if src not in PIN_KINDS or dst not in PIN_KINDS:
        return False
    return src == dst


def bus_class(kind: Any) -> str:
    """``value``, ``when``, or ``address`` for a live or legacy kind."""
    live = canonical_kind(kind)
    if live in ADDRESSING_KINDS:
        return "address"
    if live in PULSE_KINDS:
        return "when"
    return "value"


def seat_pin_name(name: Any) -> str:
    """Replacement pin name for a saved end, or the name unchanged."""
    text = str(name or "").strip()
    return LEGACY_PIN_NAMES.get(text, text)


def resolve_pin_name(name: Any, declared: Sequence[str]) -> str:
    """Pin a saved end lands on.

    The saved name wins when the model still declares it. Otherwise a legacy
    name moves to the pin that replaced it, when that pin is declared. The
    canvas does the same check with the hosted attribute instead of this list.
    """
    text = str(name or "").strip()
    have = {str(item) for item in declared}
    if text in have:
        return text
    seated = LEGACY_PIN_NAMES.get(text)
    if seated and seated in have:
        return seated
    return text


def address_channel(member_id: str) -> str:
    """Redis channel an addressing cable publishes on.

    This is ``WORK:<member id>`` from ``samdesk_contracts.wire.work``. The
    runner does not invent a second channel.
    """
    return work_channel(member_id)


def validate_pin_value(kind: Any, value: Any) -> Any:
    """JSON-ready value for a value-kind pin. Pulses and addresses have none.

    Strings stay strings (a repo URL, a grant name, a model id). ``folder``
    is a grant name or ``""``, never a path. ``json`` is one packet:
    ``event``, ``delivery``, and ``body``, the same three keys as
    ``samdesk_contracts.json_cable``. ``signal`` and ``gate`` are finite
    numbers. ``color`` is three finite numbers. The bus does not clamp them.
    """
    live = canonical_kind(kind)
    if live not in VALUE_KINDS:
        raise ProtocolError(f"{live} carries no value")
    if live in ("signal", "gate"):
        return _finite(live, value)
    if live == "color":
        if not isinstance(value, (list, tuple)) or len(value) != 3:
            raise ProtocolError(f"color value must be three numbers, got {value!r}")
        return [_finite("color", item) for item in value]
    if live in _STRING_KINDS:
        if not isinstance(value, str):
            raise ProtocolError(f"{live} value must be a string, got {type(value).__name__}")
        if live == "folder" and value != "" and not is_folder_name(value):
            raise ProtocolError(f"folder cable carries a grant name, not {value!r}")
        return value
    if live == "json":
        return _json_packet(value)
    raise ProtocolError(f"unknown cable kind {live!r}")


def _finite(kind: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProtocolError(f"{kind} value must be a number, got {value!r}")
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        raise ProtocolError(f"{kind} value must be finite, got {value!r}")
    return number


def _json_packet(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ProtocolError("json value must be an object with event, delivery, and body")
    if "body" not in value:
        raise ProtocolError("json value requires body")
    event = value.get("event")
    delivery = value.get("delivery")
    if not isinstance(event, str) or not isinstance(delivery, str):
        raise ProtocolError("json event and delivery must be strings")
    body = _json_copy(value.get("body"), "json body")
    return {"event": event, "delivery": delivery, "body": body}


def _json_copy(value: Any, what: str) -> Any:
    import json

    try:
        return json.loads(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ProtocolError(f"{what} is not JSON") from exc
