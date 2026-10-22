"""Scheduler queue: hold WORK, release it to a factory when ready.

A Scheduler member is a WORK sink and a WORK source. Incoming hashes stay
addressed to this sink. A release mints a new hash on each cabled factory
sink. The inbound id is the job the board shows; ``outbound_id`` is the
order the factory launched.

(LIST) SCHEDULEQUEUE:<sink_id>
  inbound order ids, oldest first. The manager rewrites this from its
  in-memory line so a restart does not follow Redis SCAN order.

(HASH) SCHEDULEMODE:<sink_id>
  mode: ``parallel`` or ``serial``

(HASH) SCHEDULETARGET:<sink_id>
  sinks: JSON list of factory member ids the WORK out pin is cabled to

(HASH) SCHEDULEJOB:<order_id>
  inbound job: title, issue, after, outbound_id, status, sink_id
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, Mapping, Optional

from samdesk_contracts.wire._fields import one_of, require, stripped
from samdesk_contracts.wire.cloud import (
    CLOUDRUN_PREFIX,
    cloudsettled_key,
    parse_cloudfinished,
    parse_cloudrun,
)
from samdesk_contracts.wire.factory import (
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_FINISHED,
    STATUS_STARTUP_ERROR,
)
from samdesk_contracts.wire.remote import REMOTERUN_PREFIX, parse_queue_ids

MODE_PARALLEL = "parallel"
MODE_SERIAL = "serial"
SCHEDULE_MODES = frozenset({MODE_PARALLEL, MODE_SERIAL})

STATUS_WAITING = "waiting"
STATUS_BLOCKED = "blocked"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
JOB_STATUSES = frozenset(
    {STATUS_WAITING, STATUS_BLOCKED, STATUS_RUNNING, STATUS_DONE, STATUS_FAILED}
)
TERMINAL_JOBS = frozenset({STATUS_DONE, STATUS_FAILED})
FAILED_RUNS = frozenset({STATUS_ERROR, STATUS_CANCELLED, STATUS_STARTUP_ERROR})

SCHEDULEQUEUE_PREFIX = "SCHEDULEQUEUE:"
SCHEDULEMODE_PREFIX = "SCHEDULEMODE:"
SCHEDULETARGET_PREFIX = "SCHEDULETARGET:"
SCHEDULEJOB_PREFIX = "SCHEDULEJOB:"

# Ticket bodies often write the predecessor as a line of English.
_AFTER = re.compile(
    r"(?im)(?:depends[- ]on|after|blocked[- ]by)\s*:?\s*#?([A-Za-z0-9._-]+)"
)

__all__ = [
    "FAILED_RUNS",
    "JOB_STATUSES",
    "MODE_PARALLEL",
    "MODE_SERIAL",
    "SCHEDULEJOB_PREFIX",
    "SCHEDULEMODE_PREFIX",
    "SCHEDULEQUEUE_PREFIX",
    "SCHEDULETARGET_PREFIX",
    "SCHEDULE_MODES",
    "STATUS_BLOCKED",
    "STATUS_DONE",
    "STATUS_FAILED",
    "STATUS_RUNNING",
    "STATUS_WAITING",
    "TERMINAL_JOBS",
    "job_fields",
    "job_key",
    "mode_key",
    "normalize_after",
    "parse_after",
    "parse_job",
    "parse_mode",
    "parse_queue_ids",
    "parse_targets",
    "queue_key",
    "settled_for",
    "target_key",
    "targets_json",
]


def queue_key(sink_id: str) -> str:
    text = stripped(sink_id)
    if not text:
        raise ValueError("SCHEDULEQUEUE requires a sink_id")
    return f"{SCHEDULEQUEUE_PREFIX}{text}"


def mode_key(sink_id: str) -> str:
    text = stripped(sink_id)
    if not text:
        raise ValueError("SCHEDULEMODE requires a sink_id")
    return f"{SCHEDULEMODE_PREFIX}{text}"


def target_key(sink_id: str) -> str:
    text = stripped(sink_id)
    if not text:
        raise ValueError("SCHEDULETARGET requires a sink_id")
    return f"{SCHEDULETARGET_PREFIX}{text}"


def job_key(order_id: str) -> str:
    text = stripped(order_id)
    if not text:
        raise ValueError("SCHEDULEJOB requires an order_id")
    return f"{SCHEDULEJOB_PREFIX}{text}"


def parse_mode(raw: Any) -> str:
    text = stripped(raw).lower()
    if text in SCHEDULE_MODES:
        return text
    return MODE_SERIAL


def targets_json(sinks: Iterable[str]) -> str:
    clean: list[str] = []
    for sink in sinks:
        text = stripped(sink)
        if text and text not in clean:
            clean.append(text)
    return json.dumps(clean)


def parse_targets(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode()
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            decoded = json.loads(text)
        except ValueError:
            return []
    else:
        decoded = raw
    if not isinstance(decoded, list):
        return []
    out: list[str] = []
    for item in decoded:
        text = stripped(item)
        if text and text not in out:
            out.append(text)
    return out


def normalize_after(value: Any) -> str:
    """Issue number or order id. Leading ``#`` is dropped. Empty is none."""
    text = stripped(value).lstrip("#")
    if text.lower() in {"none", "null", "-"}:
        return ""
    return text


def parse_after(*texts: Any) -> str:
    """First ``Depends-on`` / ``After`` / ``Blocked by`` token in ``texts``."""
    for raw in texts:
        match = _AFTER.search(str(raw or ""))
        if match:
            return normalize_after(match.group(1))
    return ""


def job_fields(
    *,
    order_id: str,
    title: str = "",
    issue: str = "",
    after: str = "",
    outbound_id: str = "",
    status: str = STATUS_WAITING,
    sink_id: str = "",
) -> dict[str, str]:
    fields = {
        "order_id": stripped(order_id),
        "title": stripped(title),
        "issue": stripped(issue).lstrip("#"),
        "after": normalize_after(after),
        "outbound_id": stripped(outbound_id),
        "status": one_of("SCHEDULEJOB", "status", stripped(status), JOB_STATUSES),
        "sink_id": stripped(sink_id),
    }
    require("SCHEDULEJOB", fields, ("order_id",))
    return fields


def parse_job(fields: Mapping[str, Any]) -> dict[str, str]:
    parsed = {
        "order_id": stripped(fields.get("order_id")),
        "title": stripped(fields.get("title")),
        "issue": stripped(fields.get("issue")).lstrip("#"),
        "after": normalize_after(fields.get("after")),
        "outbound_id": stripped(fields.get("outbound_id")),
        "status": stripped(fields.get("status")) or STATUS_WAITING,
        "sink_id": stripped(fields.get("sink_id")),
    }
    require("SCHEDULEJOB", parsed, ("order_id",))
    if parsed["status"] not in JOB_STATUSES:
        parsed["status"] = STATUS_WAITING
    return parsed


def _run_outcome(fields: Mapping[str, Any]) -> Optional[dict[str, str]]:
    """A factory outcome if this hash is a settled run, else ``None``."""
    status = stripped(fields.get("status"))
    pr_url = stripped(fields.get("pr_url"))
    order_id = stripped(fields.get("order_id"))
    if not order_id:
        return None
    if status in FAILED_RUNS:
        return {
            "order_id": order_id,
            "status": status,
            "pr_url": pr_url,
            "issue": stripped(fields.get("issue")).lstrip("#"),
        }
    if pr_url or status == STATUS_FINISHED:
        return {
            "order_id": order_id,
            "status": status or STATUS_FINISHED,
            "pr_url": pr_url,
            "issue": stripped(fields.get("issue")).lstrip("#"),
        }
    return None


def _scan_runs(redis: Any, prefix: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    try:
        keys = redis.scan_iter(match=f"{prefix}*", count=100)
    except Exception:
        return out
    for key in keys:
        try:
            raw = redis.hgetall(key)
        except Exception:
            continue
        if not raw:
            continue
        try:
            parsed = parse_cloudrun(raw)
        except ValueError:
            parsed = {str(k): "" if v is None else str(v) for k, v in raw.items()}
        out.append(parsed)
    return out


def settled_for(
    redis: Any, *, order_id: str = "", issue: str = ""
) -> Optional[dict[str, str]]:
    """Factory outcome for an order id or issue number, if one exists.

    Looks at ``CLOUDSETTLED``, then live ``CLOUDRUN`` / ``REMOTERUN`` hashes
    that already hold a pull URL or a terminal status. A miss is ``None``.
    """
    wanted_order = stripped(order_id)
    wanted_issue = stripped(issue).lstrip("#")
    if not wanted_order and not wanted_issue:
        return None
    if wanted_order:
        try:
            raw = redis.hgetall(cloudsettled_key(wanted_order))
        except Exception:
            raw = None
        if raw:
            try:
                return parse_cloudfinished(raw)
            except ValueError:
                outcome = _run_outcome(raw)
                if outcome is not None:
                    return outcome
    for prefix in (CLOUDRUN_PREFIX, REMOTERUN_PREFIX):
        for run in _scan_runs(redis, prefix):
            if wanted_order and stripped(run.get("order_id")) == wanted_order:
                outcome = _run_outcome(run)
                if outcome is not None:
                    return outcome
            if wanted_issue and stripped(run.get("issue")).lstrip("#") == wanted_issue:
                outcome = _run_outcome(run)
                if outcome is not None:
                    return outcome
                try:
                    settled = redis.hgetall(
                        cloudsettled_key(stripped(run.get("order_id")))
                    )
                except Exception:
                    settled = None
                if settled:
                    try:
                        return parse_cloudfinished(settled)
                    except ValueError:
                        pass
    return None
