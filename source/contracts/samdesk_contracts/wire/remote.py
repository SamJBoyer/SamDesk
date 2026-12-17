"""CursorRemoteFactory run registry: a cloud agent on a named local machine.

Orders still arrive as WORK. Failure and operator cancel still write
``CLOUDFINISHED`` — the same stream CursorCloudFactory uses — because that is the
cancel contract. Live hashes are ``REMOTERUN:<agent_id>`` so a CursorCloudFactory
board does not follow a machine agent, and this board does not follow a
Cursor VM.

The factory loop calls the cloud-shaped names (``cloudrun_key``,
``parse_cloudrun``, ``CLOUDRUN_PREFIX``). On this module those names address
``REMOTERUN``.

(HASH) CLOUDMACHINES
  - names: JSON list of connected personal-machine display names

(HASH) CLOUDTARGET:<input_id>
  - machine: the dropdown selection for that CursorRemoteFactory member

(LIST) CLOUDQUEUE:<input_id>
  - order ids waiting to launch, oldest first. The manager rewrites this
    from its in-memory line so a restart does not follow Redis SCAN order.
(HASH) CLOUDQUEUEMETA:<input_id>
  - order_id -> JSON ``{"attempts": n, "retry_at": epoch}`` for a held order
    whose launch failed, so a restart keeps its backoff and attempt count.
"""

from __future__ import annotations

import json
from typing import Any, Iterable, Mapping

from samdesk_contracts.wire._fields import stripped
from samdesk_contracts.wire.cloud import (
    CLOUDFINISHED_MAXLEN,
    CLOUDFINISHED_STREAM,
    CLOUDSETTLED_PREFIX,
    CLOUDSETTLED_SEQ,
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_FINISHED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_STARTUP_ERROR,
    TERMINAL_STATUSES,
    cloudfinished_fields,
    cloudsettled_key,
    cloudrun_fields as _cloud_run_fields,
    parse_cloudfinished,
    parse_cloudrun as _parse_cloud_run,
    publish_finished,
)

REMOTERUN_PREFIX = "REMOTERUN:"
CLOUDMACHINES_KEY = "CLOUDMACHINES"
CLOUDTARGET_PREFIX = "CLOUDTARGET:"
CLOUDQUEUE_PREFIX = "CLOUDQUEUE:"
# Retry state of the held orders: a hash order_id -> JSON ``{"attempts", "retry_at"}``
# (``retry_at`` is epoch seconds). Its name must not match ``CLOUDQUEUE:*``.
CLOUDQUEUEMETA_PREFIX = "CLOUDQUEUEMETA:"

# Aliases the shared factory loop already calls.
CLOUDRUN_PREFIX = REMOTERUN_PREFIX

__all__ = [
    "CLOUDMACHINES_KEY",
    "CLOUDFINISHED_MAXLEN",
    "CLOUDFINISHED_STREAM",
    "CLOUDRUN_PREFIX",
    "CLOUDQUEUEMETA_PREFIX",
    "CLOUDQUEUE_PREFIX",
    "CLOUDSETTLED_PREFIX",
    "CLOUDSETTLED_SEQ",
    "CLOUDTARGET_PREFIX",
    "REMOTERUN_PREFIX",
    "STATUS_CANCELLED",
    "STATUS_ERROR",
    "STATUS_FINISHED",
    "STATUS_QUEUED",
    "STATUS_RUNNING",
    "STATUS_STARTUP_ERROR",
    "TERMINAL_STATUSES",
    "agent_id_from_key",
    "cloudfinished_fields",
    "cloudrun_fields",
    "cloudrun_key",
    "cloudqueue_key",
    "cloudsettled_key",
    "cloudtarget_key",
    "machine_names_json",
    "parse_cloudfinished",
    "parse_cloudrun",
    "parse_machine_names",
    "parse_queue_ids",
    "parse_remoterun",
    "publish_finished",
    "remoterun_fields",
    "remoterun_key",
]


def remoterun_key(agent_id: str) -> str:
    text = stripped(agent_id)
    if not text:
        raise ValueError("REMOTERUN requires an agent_id")
    return f"{REMOTERUN_PREFIX}{text}"


def agent_id_from_key(key: str) -> str:
    if not str(key).startswith(REMOTERUN_PREFIX):
        raise ValueError(f"Key {key!r} is not a {REMOTERUN_PREFIX}* hash")
    agent_id = str(key)[len(REMOTERUN_PREFIX) :]
    if not agent_id:
        raise ValueError(f"Empty agent_id in key {key!r}")
    return agent_id


def cloudtarget_key(input_id: str) -> str:
    text = stripped(input_id)
    if not text:
        raise ValueError("CLOUDTARGET requires an input_id")
    return f"{CLOUDTARGET_PREFIX}{text}"


def cloudqueue_key(input_id: str) -> str:
    text = stripped(input_id)
    if not text:
        raise ValueError("CLOUDQUEUE requires an input_id")
    return f"{CLOUDQUEUE_PREFIX}{text}"


def cloudqueuemeta_key(input_id: str) -> str:
    text = stripped(input_id)
    if not text:
        raise ValueError("CLOUDQUEUEMETA requires an input_id")
    return f"{CLOUDQUEUEMETA_PREFIX}{text}"


def parse_queue_ids(raw: Any) -> list[str]:
    """Order ids from a ``CLOUDQUEUE`` list, oldest first."""
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, (bytes, bytearray)):
            item = item.decode()
        text = stripped(item)
        if text and text not in out:
            out.append(text)
    return out


def remoterun_fields(
    *,
    order_id: str,
    repo_url: str,
    title: str,
    status: str,
    machine: str,
    pr_url: str = "",
    run_id: str = "",
    issue: str = "",
    repo: str = "",
    ref: str = "",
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
    name = stripped(machine)
    if not name:
        raise ValueError("REMOTERUN requires a machine")
    fields["machine"] = name
    return fields


def parse_remoterun(fields: Mapping[str, Any]) -> dict[str, str]:
    parsed = _parse_cloud_run(fields)
    parsed["machine"] = stripped(fields.get("machine"))
    if not parsed["machine"]:
        raise ValueError("REMOTERUN requires a machine")
    return parsed


def machine_names_json(names: Iterable[str]) -> str:
    clean: list[str] = []
    for name in names:
        text = stripped(name)
        if text and text not in clean:
            clean.append(text)
    return json.dumps(clean)


def parse_machine_names(raw: Any) -> list[str]:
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
    return [name for name in (stripped(item) for item in decoded) if name]


cloudrun_key = remoterun_key
cloudrun_fields = remoterun_fields
parse_cloudrun = parse_remoterun
