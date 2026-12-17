"""ClaudeCodeFactory run registry: the Claude Code CLI in this container.

Orders still arrive as WORK. The outcome is still the shared ``CLOUDSETTLED``
row (and ``CLOUDFINISHED`` for failure and cancel), because the board and the
claims already read those. Only the live hashes and the held line have their own
names, so a CursorCloudFactory board does not follow a Claude process and the
reverse.

The factory loop calls the cloud-shaped names (``cloudrun_key``,
``parse_cloudrun``, ``CLOUDRUN_PREFIX``, ``cloudqueue_key``). On this module those
names address ``CLAUDECODERUN`` and ``CLAUDECODEQUEUE``.

(HASH) CLAUDECODERUN:<run_key>
  - the ``CLOUDRUN`` fields (``order_id``, ``repo_url``, ``title``, ``status``,
    ``pr_url``, ``run_id``, ``issue``, ``repo``, ``ref``) plus, set by the
    back-end:
  - ``run_id``: the Claude session id (the back-end picks it and the runner
    passes it as ``--session-id``, so it is known before the process runs)
  - ``pid``: the CLI's pid in agent-host, once the runner reports it
  - ``branch``: the branch the agent works on
  - ``input_id``: the factory member that launched it (``MAX_AGENTS`` counts per
    member)
  - ``events_offset``, ``stream_summary``: how far ``events.jsonl`` has been read
    into the trace, and the small summary kept across polls (manager state)
  ``run_key`` is ``cc-<order_id>``. The run itself lives in agent-host; the job
  and run files are ``source/contracts/agent-control.md``.

(LIST) CLAUDECODEQUEUE:<input_id>
  - order ids waiting to launch, oldest first (``MAX_AGENTS`` busy, or a launch
    waiting out a retry). Rewritten from the manager's in-memory line so a
    restart recovers it. Only orders that reached it come back.
(HASH) CLAUDECODEQUEUEMETA:<input_id>
  - order_id -> JSON ``{"attempts": n, "retry_at": epoch}``, as ``CLOUDQUEUEMETA``.

``CLOUDSETTLED:<order_id>`` and ``CLOUDFINISHED`` rows may carry an extra
``detail`` field here (why an order is ``error``: no PR, usage limit, timeout).
``parse_cloudfinished`` ignores it.
"""

from __future__ import annotations

from typing import Any, Mapping

from samdesk_contracts.wire._fields import stripped
from samdesk_contracts.wire.cloud import (
    CLOUDFINISHED_MAXLEN,
    CLOUDFINISHED_STREAM,
    CLOUDSETTLED_PREFIX,
    CLOUDSETTLED_SEQ,
    SETTLE_DROP,
    SETTLE_FIX_DONE,
    SETTLE_FIX_URL,
    SETTLE_HANDOFF,
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_FINISHED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_STARTUP_ERROR,
    TERMINAL_STATUSES,
    cloudfinished_fields as _cloud_finished_fields,
    cloudrun_fields as _cloud_run_fields,
    cloudsettled_key,
    parse_cloudfinished,
    parse_cloudrun as _parse_cloud_run,
    publish_finished,
)
from samdesk_contracts.wire.remote import parse_queue_ids

CLAUDECODERUN_PREFIX = "CLAUDECODERUN:"
CLAUDECODEQUEUE_PREFIX = "CLAUDECODEQUEUE:"
# Name must not match ``CLAUDECODEQUEUE:*``.
CLAUDECODEQUEUEMETA_PREFIX = "CLAUDECODEQUEUEMETA:"
RUN_KEY_PREFIX = "cc-"
DETAIL_MAXLEN = 500

# Aliases the shared factory loop already calls.
CLOUDRUN_PREFIX = CLAUDECODERUN_PREFIX
CLOUDQUEUE_PREFIX = CLAUDECODEQUEUE_PREFIX
CLOUDQUEUEMETA_PREFIX = CLAUDECODEQUEUEMETA_PREFIX

__all__ = [
    "CLAUDECODEQUEUEMETA_PREFIX",
    "CLAUDECODEQUEUE_PREFIX",
    "CLAUDECODERUN_PREFIX",
    "CLOUDFINISHED_MAXLEN",
    "CLOUDFINISHED_STREAM",
    "CLOUDQUEUEMETA_PREFIX",
    "CLOUDQUEUE_PREFIX",
    "CLOUDRUN_PREFIX",
    "CLOUDSETTLED_PREFIX",
    "CLOUDSETTLED_SEQ",
    "DETAIL_MAXLEN",
    "RUN_KEY_PREFIX",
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
    "claudecoderun_fields",
    "claudecoderun_key",
    "cloudfinished_fields",
    "cloudqueue_key",
    "cloudqueuemeta_key",
    "cloudrun_fields",
    "cloudrun_key",
    "cloudsettled_key",
    "order_id_from_run_key",
    "parse_cloudfinished",
    "parse_cloudrun",
    "parse_claudecoderun",
    "parse_queue_ids",
    "publish_finished",
    "run_key_for_order",
]


def run_key_for_order(order_id: str) -> str:
    """``cc-<order_id>``: the id the registry, the trace and the workspace share."""
    text = stripped(order_id)
    if not text:
        raise ValueError("a Claude Code run requires an order_id")
    return f"{RUN_KEY_PREFIX}{text}"


def order_id_from_run_key(run_key: str) -> str:
    text = stripped(run_key)
    if not text.startswith(RUN_KEY_PREFIX) or len(text) == len(RUN_KEY_PREFIX):
        raise ValueError(f"{run_key!r} is not a Claude Code run key")
    return text[len(RUN_KEY_PREFIX) :]


def claudecoderun_key(run_key: str) -> str:
    text = stripped(run_key)
    if not text:
        raise ValueError("CLAUDECODERUN requires a run_key")
    return f"{CLAUDECODERUN_PREFIX}{text}"


def agent_id_from_key(key: str) -> str:
    if not str(key).startswith(CLAUDECODERUN_PREFIX):
        raise ValueError(f"Key {key!r} is not a {CLAUDECODERUN_PREFIX}* hash")
    run_key = str(key)[len(CLAUDECODERUN_PREFIX) :]
    if not run_key:
        raise ValueError(f"Empty run_key in key {key!r}")
    return run_key


def cloudqueue_key(input_id: str) -> str:
    text = stripped(input_id)
    if not text:
        raise ValueError("CLAUDECODEQUEUE requires an input_id")
    return f"{CLAUDECODEQUEUE_PREFIX}{text}"


def cloudqueuemeta_key(input_id: str) -> str:
    text = stripped(input_id)
    if not text:
        raise ValueError("CLAUDECODEQUEUEMETA requires an input_id")
    return f"{CLAUDECODEQUEUEMETA_PREFIX}{text}"


def claudecoderun_fields(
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
    pid: str = "",
    branch: str = "",
    input_id: str = "",
) -> dict[str, str]:
    fields = _cloud_run_fields(
        order_id=order_id,
        repo_url=repo_url,
        title=title,
        status=status,
        pr_url=pr_url,
        run_id=run_id,
        issue=issue,
        repo=repo,
        ref=ref,
    )
    fields["pid"] = stripped(pid)
    fields["session_id"] = stripped(run_id)
    fields["branch"] = stripped(branch)
    fields["input_id"] = stripped(input_id)
    return fields


def parse_claudecoderun(fields: Mapping[str, Any]) -> dict[str, str]:
    parsed = _parse_cloud_run(fields)
    for name in ("pid", "session_id", "branch", "input_id"):
        parsed[name] = stripped(fields.get(name))
    return parsed


def cloudfinished_fields(
    *,
    order_id: str,
    status: str,
    agent_id: str = "",
    pr_url: str = "",
    detail: str = "",
) -> dict[str, str]:
    """``CLOUDFINISHED`` fields, plus ``detail`` when there is something to say."""
    fields = _cloud_finished_fields(
        order_id=order_id, status=status, agent_id=agent_id, pr_url=pr_url
    )
    text = " ".join(stripped(detail).split())
    if text:
        fields["detail"] = text[:DETAIL_MAXLEN]
    return fields


cloudrun_key = claudecoderun_key
cloudrun_fields = claudecoderun_fields
parse_cloudrun = parse_claudecoderun
