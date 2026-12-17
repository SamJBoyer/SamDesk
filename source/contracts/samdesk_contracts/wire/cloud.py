"""CursorCloudFactory run registry: live hashes and failure finishes.

Orders arrive as WORK (see ``wire.work``): a hash plus a PUBLISH on the
factory member's input id. This module is the factory's own loop after that —
a hash per live Cursor agent, and a finished stream for failure / cancel.

(STREAM, db named by REDIS_URL) CLOUDFINISHED
  - agent_id, order_id, status, pr_url
    agent_id is empty when no agent exists: startup_error, or cancelled before launch

(HASH) CLOUDRUN:<agent_id>
  - order_id, repo_url, title, status, pr_url, run_id, issue, repo, ref
  ``issue`` is the GitHub issue number (empty when the order is not a ticket).
  ``repo`` is ``owner/name`` so a later pass can update that ticket without
  parsing the clone URL again.
  ``ref`` is the branch the order named. Empty when the order left it empty
  (the runtime then picks a base). A ref other than ``dev``, ``agents``,
  ``master``, or ``main`` is a fix on a branch that already has a pull
  request. Hashes written before this field still parse; the missing key
  reads as empty.

A cloud agent clones the repo onto Cursor's own VM and pushes a branch, so
``repo_url`` is the whole input and a pull request is the whole output.
``order_id`` is minted before launch and survives the round trip, so a FE row
can be reconciled with its run after a restart, when the only other identifier
is Cursor's ``bc-`` agent id.
"""

from __future__ import annotations

from typing import Any, Mapping

from samdesk_contracts.wire._fields import one_of, require, stripped
from samdesk_contracts.wire.factory import (
    DEFAULT_MODEL,
    DEFAULT_STARTING_REF,
    RUN_STATUSES,
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_FINISHED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_STARTUP_ERROR,
    TERMINAL_STATUSES,
    is_terminal,
    normalize_status,
)
from samdesk_contracts.wire.work import expire_settled_work, new_order_id, work_key

CLOUDFINISHED_STREAM = "CLOUDFINISHED"
# Approximate cap. Settlement does not live on this stream: ``CLOUDSETTLED``
# is the record ``settled_order`` reads, so trimming cannot relaunch a cancel.
CLOUDFINISHED_MAXLEN = 10_000
CLOUDRUN_PREFIX = "CLOUDRUN:"
CLOUDSETTLED_PREFIX = "CLOUDSETTLED:"
# Written before a launch is attempted and removed once its outcome is known.
# One that is left behind (a crash) means a paid agent may exist that no
# ``CLOUDRUN`` names: the order is never launched again.
CLOUDLAUNCHING_PREFIX = "CLOUDLAUNCHING:"
# Counter, not a hash. The name must not match ``CLOUDSETTLED:*``.
CLOUDSETTLED_SEQ = "CLOUDSETTLED_SEQ"
CLOUD_AGENT_ID_PREFIX = "bc-"
# Manager state on a ``CLOUDRUN`` hash whose agent is being stopped
# (``cancel_pending``): what to record once the stop is confirmed. Not wire
# fields; ``parse_cloudrun`` leaves them out. A reader (the board) treats a
# ``handoff`` / ``fix_url`` / ``fix_done`` run that is not yet terminal as still
# running, "stopping agent", not finished.
SETTLE_DROP = "drop"
SETTLE_HANDOFF = "handoff"
SETTLE_FIX_URL = "fix_url"
SETTLE_FIX_DONE = "fix_done"

__all__ = [
    "CLOUDFINISHED_MAXLEN",
    "CLOUDFINISHED_STREAM",
    "CLOUDLAUNCHING_PREFIX",
    "CLOUDRUN_PREFIX",
    "CLOUDSETTLED_PREFIX",
    "CLOUDSETTLED_SEQ",
    "CLOUD_AGENT_ID_PREFIX",
    "DEFAULT_MODEL",
    "DEFAULT_STARTING_REF",
    "RUN_STATUSES",
    "SETTLE_DROP",
    "SETTLE_FIX_DONE",
    "SETTLE_FIX_URL",
    "SETTLE_HANDOFF",
    "STATUS_CANCELLED",
    "STATUS_ERROR",
    "STATUS_FINISHED",
    "STATUS_QUEUED",
    "STATUS_RUNNING",
    "STATUS_STARTUP_ERROR",
    "TERMINAL_STATUSES",
    "agent_id_from_key",
    "cloudlaunching_key",
    "cloudsettled_key",
    "cloudfinished_fields",
    "cloudrun_fields",
    "cloudrun_key",
    "is_cloud_agent_id",
    "is_terminal",
    "new_order_id",
    "normalize_status",
    "parse_cloudfinished",
    "parse_cloudrun",
    "publish_finished",
]


def cloudrun_key(agent_id: str) -> str:
    text = stripped(agent_id)
    if not text:
        raise ValueError("CLOUDRUN requires an agent_id")
    return f"{CLOUDRUN_PREFIX}{text}"


def agent_id_from_key(key: str) -> str:
    if not key.startswith(CLOUDRUN_PREFIX):
        raise ValueError(f"Key {key!r} is not a {CLOUDRUN_PREFIX}* hash")
    agent_id = key[len(CLOUDRUN_PREFIX) :]
    if not agent_id:
        raise ValueError(f"Empty agent_id in key {key!r}")
    return agent_id


def is_cloud_agent_id(agent_id: str) -> bool:
    """Cursor routes ``bc-`` prefixed ids to the cloud API; anything else is local."""
    return stripped(agent_id).startswith(CLOUD_AGENT_ID_PREFIX)


# --- CLOUDFINISHED ---------------------------------------------------------


def cloudfinished_fields(
    *,
    order_id: str,
    status: str,
    agent_id: str = "",
    pr_url: str = "",
) -> dict[str, str]:
    """``agent_id`` is empty when no agent exists.

    That is ``startup_error`` (the run never started) and ``cancelled`` (the
    order was rejected before Cursor minted an id). A run that executed always
    carries its ``bc-`` id.
    """
    fields = {
        "agent_id": stripped(agent_id),
        "order_id": stripped(order_id),
        "status": one_of(
            "CLOUDFINISHED", "status", stripped(status), TERMINAL_STATUSES
        ),
        "pr_url": stripped(pr_url),
    }
    require("CLOUDFINISHED", fields, ("order_id",))
    if not fields["agent_id"] and fields["status"] not in {
        STATUS_STARTUP_ERROR,
        STATUS_CANCELLED,
    }:
        raise ValueError(
            "CLOUDFINISHED requires agent_id unless status is "
            f"{STATUS_STARTUP_ERROR} or {STATUS_CANCELLED}"
        )
    return fields


def parse_cloudfinished(fields: Mapping[str, Any]) -> dict[str, str]:
    parsed = {
        "agent_id": stripped(fields.get("agent_id")),
        "order_id": stripped(fields.get("order_id")),
        "status": stripped(fields.get("status")),
        "pr_url": stripped(fields.get("pr_url")),
    }
    require("CLOUDFINISHED", parsed, ("order_id", "status"))
    one_of("CLOUDFINISHED", "status", parsed["status"], TERMINAL_STATUSES)
    return parsed


def cloudlaunching_key(order_id: str) -> str:
    text = stripped(order_id)
    if not text:
        raise ValueError("CLOUDLAUNCHING requires an order_id")
    return f"{CLOUDLAUNCHING_PREFIX}{text}"


def cloudsettled_key(order_id: str) -> str:
    """Durable outcome for one order. Survives ``CLOUDFINISHED`` trimming."""
    text = stripped(order_id)
    if not text:
        raise ValueError("CLOUDSETTLED requires an order_id")
    return f"{CLOUDSETTLED_PREFIX}{text}"


def publish_finished(
    redis: Any,
    fields: Mapping[str, str],
    *,
    stream: bool = True,
) -> None:
    """Remember an outcome, and append ``CLOUDFINISHED`` unless ``stream`` is false.

    Handoff stores ``finished`` plus the pull URL here and does not touch the
    stream. Failure and cancel do both. ``seq`` is only on the hash, so a
    reader can tell which of two outcomes for one ticket is newer after the
    stream has been trimmed. The order's ``WORK`` hash gets a time to live
    (``work.SETTLED_WORK_TTL_SEC``).
    """
    order_id = stripped(fields.get("order_id"))
    if not order_id:
        raise ValueError("CLOUDSETTLED requires an order_id")
    seq = redis.incr(CLOUDSETTLED_SEQ)
    stored = {str(key): "" if value is None else str(value) for key, value in fields.items()}
    stored["order_id"] = order_id
    stored["seq"] = str(seq)
    # The durable row keeps the ticket the order was for. The ``WORK`` hash
    # that names it expires; ``claims.issue_claims`` still needs the number.
    try:
        work = redis.hgetall(work_key(order_id)) or {}
    except Exception:  # noqa: BLE001 - housekeeping
        work = {}
    for name, value in (
        ("issue", work.get("issue") or work.get("ticket")),
        ("repo_url", work.get("repo_url")),
        ("repo", work.get("repo")),
    ):
        if stripped(value) and not stripped(stored.get(name)):
            stored[name] = stripped(value)
    redis.hset(cloudsettled_key(order_id), mapping=stored)
    # The order is settled: its WORK hash no longer lives forever.
    expire_settled_work(redis, order_id)
    if not stream:
        return
    redis.xadd(
        CLOUDFINISHED_STREAM,
        {key: value for key, value in stored.items() if key not in {"seq", "issue", "repo_url", "repo"}},
        maxlen=CLOUDFINISHED_MAXLEN,
        approximate=True,
    )


# --- CLOUDRUN:<agent_id> --------------------------------------------------


def cloudrun_fields(
    *,
    order_id: str,
    repo_url: str,
    title: str,
    status: str,
    pr_url: str = "",
    run_id: str = "",
    issue: str = "",
    repo: str = "",
    ref: str = "",
) -> dict[str, str]:
    fields = {
        "order_id": stripped(order_id),
        "repo_url": stripped(repo_url),
        "title": stripped(title),
        "status": one_of("CLOUDRUN", "status", stripped(status), RUN_STATUSES),
        "pr_url": stripped(pr_url),
        "run_id": stripped(run_id),
        "issue": stripped(issue).lstrip("#"),
        "repo": stripped(repo),
        "ref": stripped(ref),
    }
    require("CLOUDRUN", fields, ("order_id", "repo_url", "title"))
    return fields


def parse_cloudrun(fields: Mapping[str, Any]) -> dict[str, str]:
    parsed = {
        "order_id": stripped(fields.get("order_id")),
        "repo_url": stripped(fields.get("repo_url")),
        "title": stripped(fields.get("title")),
        "status": stripped(fields.get("status")),
        "pr_url": stripped(fields.get("pr_url")),
        "run_id": stripped(fields.get("run_id")),
        # Missing on hashes written before issue tracking. Empty, not an error,
        # so a restarted manager can still follow those runs.
        "issue": stripped(fields.get("issue")).lstrip("#"),
        "repo": stripped(fields.get("repo")),
        "ref": stripped(fields.get("ref")),
    }
    require("CLOUDRUN", parsed, ("order_id", "repo_url", "title", "status"))
    one_of("CLOUDRUN", "status", parsed["status"], RUN_STATUSES)
    return parsed
