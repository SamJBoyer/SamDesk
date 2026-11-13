"""The vocabulary every Factory shares.

A Factory reads orders, builds somewhere for an agent to work, and reports where
the run got to. CursorCloudFactory does that with a repo URL and a Cursor-hosted VM.
The status set lives here, once, so a graph can read a status and branch on it
without asking which infrastructure produced it.

The one distinction worth keeping is ``startup_error`` versus ``error``: a run
that never started may be retried, a run that started and failed may not,
because retrying it would duplicate whatever it already did. See
``samdesk_contracts.agent_errors`` for the exceptions a runtime raises to say
which happened.
"""

from __future__ import annotations

from typing import Any, Sequence

DEFAULT_MODEL = "auto"
# First name CursorCloudFactory tries when an order leaves ``ref`` empty. The factory
# then tries ``agents``, ``master``, and ``main``, and fails if none of them
# exist on the remote. Callers that never ask the remote still use this name.
DEFAULT_STARTING_REF = "dev"

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_FINISHED = "finished"
STATUS_ERROR = "error"
STATUS_CANCELLED = "cancelled"
STATUS_STARTUP_ERROR = "startup_error"

RUN_STATUSES = frozenset(
    {
        STATUS_QUEUED,
        STATUS_RUNNING,
        STATUS_FINISHED,
        STATUS_ERROR,
        STATUS_CANCELLED,
        STATUS_STARTUP_ERROR,
    }
)
TERMINAL_STATUSES = frozenset(
    {STATUS_FINISHED, STATUS_ERROR, STATUS_CANCELLED, STATUS_STARTUP_ERROR}
)


def is_terminal(status: str) -> bool:
    """Whether a run has stopped moving, so a graph can stop watching it."""
    return str(status).strip() in TERMINAL_STATUSES


def format_model(model_id: str, params: Sequence[tuple[str, str]] = ()) -> str:
    """Wire string for a Cursor model and its parameters.

    A bare id stays bare (``grok-4.7``). Parameters follow as ``key=value``
    tokens (``grok-4.7 effort=xhigh``). That string is what a MODEL pin carries.
    """
    model_id = str(model_id or "").strip()
    bits: list[str] = []
    for key, value in params:
        name = str(key or "").strip()
        text = str(value or "").strip()
        if name and text:
            bits.append(f"{name}={text}")
    if not model_id:
        return ""
    if not bits:
        return model_id
    return f"{model_id} {' '.join(bits)}"


def model_selection(text: str) -> str | dict[str, Any]:
    """``agents.create(model=...)`` argument for a MODEL wire string.

    A bare id is returned unchanged. ``id key=value`` becomes the SDK
    selection dict ``{"id", "params"}``. Anything that is not that shape
    is returned as the original string.
    """
    raw = str(text or "").strip()
    if not raw:
        return ""
    bits = raw.split()
    if len(bits) == 1:
        return raw
    params: list[dict[str, str]] = []
    for bit in bits[1:]:
        if "=" not in bit:
            return raw
        key, value = bit.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or not value:
            return raw
        params.append({"id": key, "value": value})
    if not params:
        return bits[0]
    return {"id": bits[0], "params": params}


# Cursor's own status vocabulary, mapped onto ours. CursorCloudFactory drives agents
# through ``cursor_sdk`` and has to land on the same word for the same outcome.
_PROVIDER_STATUSES = {
    "finished": STATUS_FINISHED,
    "completed": STATUS_FINISHED,
    "success": STATUS_FINISHED,
    "error": STATUS_ERROR,
    "failed": STATUS_ERROR,
    "expired": STATUS_ERROR,
    "cancelled": STATUS_CANCELLED,
    "canceled": STATUS_CANCELLED,
    "running": STATUS_RUNNING,
    "creating": STATUS_RUNNING,
    "pending": STATUS_RUNNING,
    "queued": STATUS_RUNNING,
}


def normalize_status(raw: Any) -> str:
    """Translate a provider status into one of ours.

    Anything unrecognized is treated as still running. Guessing ``finished``
    would close a run that is still writing to a branch, and a run wrongly held
    open corrects itself on the next poll while one wrongly closed does not.
    """
    return _PROVIDER_STATUSES.get(str(raw or "").strip().lower(), STATUS_RUNNING)
