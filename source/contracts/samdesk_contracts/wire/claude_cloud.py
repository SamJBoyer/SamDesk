"""ClaudeCloudFactory run registry: a Managed Agents session paid by API tokens.

Orders still arrive as WORK. Failure and operator cancel still write
``CLOUDFINISHED`` and every outcome still lands on ``CLOUDSETTLED:<order_id>``,
the same stream and rows CursorCloudFactory and CursorRemoteFactory use,
because that is the cancel contract. Live hashes are ``CLAUDECLOUDRUN:<session_id>``
so the other factories' boards do not follow a Claude session, and this board
does not follow a Cursor VM or a machine agent.

The factory loop (``CloudFactoryManager``) calls the cloud-shaped names
(``cloudrun_key``, ``parse_cloudrun``, ``CLOUDRUN_PREFIX``). On this module
those names address ``CLAUDECLOUDRUN``. The "agent id" the loop passes around is
the Managed Agents *session* id (``sesn_...``); it is the only handle ``poll``
and ``cancel`` accept.

(HASH) CLAUDECLOUDRUN:<session_id>
  - order_id, repo_url, title, status, pr_url, run_id, issue, repo, ref
    Same fields as ``CLOUDRUN``. ``run_id`` repeats the session id once it
    exists (a session has no separate run id), so the loop follows it.

(HASH) CLAUDECLOUD:CONFIG
  - agent_id, agent_version, environment_id, vault_id, model, token_hash, updated_at
    ``token_hash`` is the SHA-256 of the GH_TOKEN the vault credential was last
    written with (never the token). A launch whose current GH_TOKEN hashes
    differently refreshes the vault credential first.
    Written by ``python -m ClaudeCloudManager setup``, read by every launch.
    Setup never creates a second agent or environment while ``agent_id`` /
    ``environment_id`` are here (it reads them, retrieves, and updates in place).
    Launch refuses to run when ``agent_id``, ``agent_version`` or
    ``environment_id`` is missing. ``vault_id`` holds the GitHub MCP credential.

(HASH) CLAUDECLOUD:LASTERROR
  - kind, message, at
    The newest authentication, credit or other account-level fault a launch hit
    (``kind`` is ``auth`` or ``credit``). ``doctor`` prints it. Overwritten, not a log.

(HASH) CLAUDECLOUD:REASON:<order_id>
  - reason, at
    Why a followed session failed (``budget reached``, ``session gave up after
    retries``, ...), written by the back-end when a poll reports an error. The
    board reads it to say *why* next to a failed order. Expires after
    ``REASON_TTL_SEC``. Orders that fail without a session (startup errors) have
    none; ``CLOUDSETTLED`` stays the only record of the outcome itself.

``CLOUDQUEUE:<input_id>`` and ``CLOUDQUEUEMETA:<input_id>`` are the shared
persistent queue (see ``wire.remote``); ``CLOUDLAUNCHING:<order_id>`` and
``CLOUDSETTLED:<order_id>`` are shared with the other factories.

A Claude session carries its own bookkeeping in the session ``metadata`` (max 8
keys): ``order_id``, ``issue``, ``graph``, ``branch``, ``repo`` (``owner/name``),
``kind`` (``order`` or ``fix``), ``fixes_pr``. ``poll`` reads ``branch`` and
``kind`` from there, so a restarted back-end can look the pull request up
without the order in hand.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any, Mapping

from samdesk_contracts.wire._fields import stripped
from samdesk_contracts.wire.cloud import (
    CLOUDFINISHED_MAXLEN,
    CLOUDFINISHED_STREAM,
    CLOUDLAUNCHING_PREFIX,
    CLOUDSETTLED_PREFIX,
    CLOUDSETTLED_SEQ,
    RUN_STATUSES,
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
    cloudfinished_fields,
    cloudlaunching_key,
    cloudrun_fields as _cloud_run_fields,
    cloudsettled_key,
    parse_cloudfinished,
    parse_cloudrun as _parse_cloud_run,
    publish_finished,
)

CLAUDECLOUDRUN_PREFIX = "CLAUDECLOUDRUN:"
CLAUDECLOUD_CONFIG_KEY = "CLAUDECLOUD:CONFIG"
CLAUDECLOUD_LASTERROR_KEY = "CLAUDECLOUD:LASTERROR"
CLAUDECLOUD_REASON_PREFIX = "CLAUDECLOUD:REASON:"
# How long a failure reason is kept: longer than a board remembers an order.
REASON_TTL_SEC = 7 * 24 * 3600
SESSION_ID_PREFIX = "sesn_"

# Aliases the shared factory loop already calls.
CLOUDRUN_PREFIX = CLAUDECLOUDRUN_PREFIX

# Fields of the stored configuration. ``agent_version`` is an integer in text.
CONFIG_FIELDS = (
    "agent_id",
    "agent_version",
    "environment_id",
    "vault_id",
    "model",
    "token_hash",
    "updated_at",
)

__all__ = [
    "CLAUDECLOUDRUN_PREFIX",
    "CLAUDECLOUD_CONFIG_KEY",
    "CLAUDECLOUD_LASTERROR_KEY",
    "CLAUDECLOUD_REASON_PREFIX",
    "CLOUDFINISHED_MAXLEN",
    "CLOUDFINISHED_STREAM",
    "CLOUDLAUNCHING_PREFIX",
    "CLOUDRUN_PREFIX",
    "CLOUDSETTLED_PREFIX",
    "CLOUDSETTLED_SEQ",
    "CONFIG_FIELDS",
    "REASON_TTL_SEC",
    "RUN_STATUSES",
    "SESSION_ID_PREFIX",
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
    "claudecloud_config_fields",
    "claudecloud_reason_key",
    "claudecloudrun_fields",
    "claudecloudrun_key",
    "cloudfinished_fields",
    "cloudlaunching_key",
    "cloudrun_fields",
    "cloudrun_key",
    "cloudsettled_key",
    "missing_config",
    "parse_claudecloud_config",
    "parse_claudecloud_reason",
    "parse_claudecloudrun",
    "parse_cloudfinished",
    "parse_cloudrun",
    "publish_finished",
    "session_id_from_key",
    "token_digest",
]


def claudecloudrun_key(session_id: str) -> str:
    text = stripped(session_id)
    if not text:
        raise ValueError("CLAUDECLOUDRUN requires a session_id")
    return f"{CLAUDECLOUDRUN_PREFIX}{text}"


def session_id_from_key(key: str) -> str:
    if not str(key).startswith(CLAUDECLOUDRUN_PREFIX):
        raise ValueError(f"Key {key!r} is not a {CLAUDECLOUDRUN_PREFIX}* hash")
    session_id = str(key)[len(CLAUDECLOUDRUN_PREFIX) :]
    if not session_id:
        raise ValueError(f"Empty session_id in key {key!r}")
    return session_id


def claudecloudrun_fields(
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
    return _cloud_run_fields(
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


def parse_claudecloudrun(fields: Mapping[str, Any]) -> dict[str, str]:
    return _parse_cloud_run(fields)


def claudecloud_reason_key(order_id: str) -> str:
    text = stripped(order_id)
    if not text:
        raise ValueError("CLAUDECLOUD:REASON requires an order_id")
    return f"{CLAUDECLOUD_REASON_PREFIX}{text}"


def parse_claudecloud_reason(raw: Mapping[str, Any] | None) -> str:
    """The stored reason text (``""`` when there is none)."""
    value = (raw or {}).get("reason")
    if isinstance(value, (bytes, bytearray)):
        value = value.decode()
    return stripped(value)


def token_digest(token: str) -> str:
    """SHA-256 hex of a token, to tell a rotated token from the stored one."""
    return hashlib.sha256(str(token or "").strip().encode("utf-8")).hexdigest()


def claudecloud_config_fields(
    *,
    agent_id: str,
    agent_version: int | str,
    environment_id: str,
    vault_id: str = "",
    model: str = "",
    token_hash: str = "",
    updated_at: float | None = None,
) -> dict[str, str]:
    """The ``CLAUDECLOUD:CONFIG`` hash ``setup`` writes."""
    fields = {
        "agent_id": stripped(agent_id),
        "agent_version": stripped(agent_version),
        "environment_id": stripped(environment_id),
        "vault_id": stripped(vault_id),
        "model": stripped(model),
        "token_hash": stripped(token_hash),
        "updated_at": f"{(time.time() if updated_at is None else updated_at):.0f}",
    }
    for name in ("agent_id", "agent_version", "environment_id"):
        if not fields[name]:
            raise ValueError(f"CLAUDECLOUD:CONFIG requires {name}")
    if not fields["agent_version"].isdigit():
        raise ValueError("CLAUDECLOUD:CONFIG agent_version must be an integer")
    return fields


def parse_claudecloud_config(raw: Mapping[str, Any] | None) -> dict[str, str]:
    """The stored configuration with every field a string. Missing ones are empty.

    Does not require the fields: ``doctor`` prints whatever exists. Use
    ``missing_config`` to decide whether a launch may run.
    """
    source = raw or {}
    out: dict[str, str] = {}
    for name in CONFIG_FIELDS:
        value = source.get(name)
        if isinstance(value, (bytes, bytearray)):
            value = value.decode()
        out[name] = stripped(value)
    return out


def missing_config(config: Mapping[str, str]) -> list[str]:
    """Names a launch needs and the stored configuration lacks."""
    need = ("agent_id", "agent_version", "environment_id")
    return [name for name in need if not stripped(config.get(name))]


cloudrun_key = claudecloudrun_key
agent_id_from_key = session_id_from_key
cloudrun_fields = claudecloudrun_fields
parse_cloudrun = parse_claudecloudrun
