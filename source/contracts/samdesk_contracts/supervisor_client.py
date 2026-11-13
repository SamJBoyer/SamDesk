"""Thin Redis stream client for Supervisor LAUNCHREQUEST / KILLREQUEST.

Connection standard: ``REDIS_URL`` (default ``redis://127.0.0.1:6379/0``).
Streams and hashes share the database named by that URL.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Mapping, Optional
from urllib.parse import urlparse, urlunparse

import redis

_log = logging.getLogger("samdesk.redis")

DEFAULT_REDIS_URL = "redis://127.0.0.1:6379/0"
# DB policy: the message bus lives in db 0 (what ``REDIS_URL`` names) and agent
# traces in db 1, so ``DEV_FLUSH_MODE`` never wipes traces.
BUS_DB = 0
TRACE_DB = 1
_localhost_redis_warned = False
ENV_FACTORY_REDIS_URL = "SAMDESK_FACTORY_REDIS_URL"
ENV_DEV_FLUSH_MODE = "DEV_FLUSH_MODE"
_DEV_FLUSH_MODE_TRUTHY = frozenset({"1", "true", "yes", "on"})
_DEV_FLUSH_MODE_FALSEY = frozenset({"0", "false", "no", "off"})
SUPERVISOR_ALIVE_KEY = "SUPERVISOR:ALIVE"
SUPERVISOR_SINGLETON_KEY = "SUPERVISOR:SINGLETON"
SUPERVISOR_NODE_NAME = "supervisor"
LAUNCHREQUEST_STREAM = "SUPERVISOR:LAUNCHREQUEST"
KILLREQUEST_STREAM = "SUPERVISOR:KILLREQUEST"
NODEEXIT_STREAM = "NODEEXIT"
# Approximate cap, same idea as the trace streams' ``MAXLEN ~``.
CONTROL_STREAM_MAXLEN = 10_000
RUNNINGNODES_PREFIX = "RUNNINGNODES:"


def _maybe_warn_localhost_redis(url: str) -> None:
    """Log once when ``REDIS_URL`` uses ``localhost`` on Windows.

    Docker-published SamDesk Redis binds ``127.0.0.1`` only. Windows often
    resolves ``localhost`` to ``::1`` first, so each new client pays a ~2s
    connect timeout before IPv4 fallback.
    """
    global _localhost_redis_warned
    if _localhost_redis_warned or sys.platform != "win32":
        return
    host, _ = redis_url_host_port(url)
    if host.lower() != "localhost":
        return
    _localhost_redis_warned = True
    _log.warning(
        "REDIS_URL uses localhost; on Windows use 127.0.0.1 instead — "
        "Docker Redis binds IPv4 only and each client may wait ~2s on ::1. "
        "Set REDIS_URL=redis://127.0.0.1:6379/0"
    )


def resolve_redis_url(redis_url: Optional[str] = None) -> str:
    """Resolve the Redis URL: explicit arg, else ``REDIS_URL``, else default."""
    raw = redis_url if redis_url is not None else os.environ.get("REDIS_URL")
    text = (raw or DEFAULT_REDIS_URL).strip()
    url = text or DEFAULT_REDIS_URL
    _maybe_warn_localhost_redis(url)
    return url


def resolve_factory_redis_url(redis_url: Optional[str] = None) -> str:
    """Redis URL for factory IPC when a dedicated bus is injected.

    ``SAMDESK_FACTORY_REDIS_URL`` wins when set; otherwise this is ``REDIS_URL``.
    """
    if redis_url is not None:
        return resolve_redis_url(redis_url)
    factory = (os.environ.get(ENV_FACTORY_REDIS_URL) or "").strip()
    if factory:
        return factory
    return resolve_redis_url()


def redis_url_host_port(redis_url: str) -> tuple[str, int]:
    """Host and port from a Redis URL (defaults: localhost / 6379)."""
    parsed = urlparse(redis_url)
    host = parsed.hostname or "localhost"
    port = parsed.port or 6379
    return host, port


def redis_url_db(redis_url: str) -> int:
    """Database index named by a Redis URL path (default 0)."""
    path = (urlparse(redis_url).path or "").lstrip("/")
    if not path:
        return 0
    first = path.split("/", 1)[0]
    try:
        return int(first)
    except ValueError:
        return 0


# Defaults for ``redis_connect``. Blocking stream reads in this repo wait at
# most a second or two, well under the read timeout.
REDIS_CONNECT_TIMEOUT = 2.0
REDIS_SOCKET_TIMEOUT = 5.0
REDIS_HEALTH_CHECK_INTERVAL = 30


def redis_url_with_db(redis_url: str, db: int) -> str:
    """Return ``redis_url`` with the path rewritten to ``/{db}``."""
    parsed = urlparse(redis_url)
    return urlunparse(parsed._replace(path=f"/{int(db)}"))


def redis_url_with_auth(redis_url: str, username: str, password: str) -> str:
    """Return ``redis_url`` with userinfo set. Host and port are unchanged.

    Callers must not log the result; it carries the password.
    """
    from urllib.parse import quote

    parsed = urlparse(redis_url)
    host = parsed.hostname or "localhost"
    user = quote(str(username), safe="")
    secret = quote(str(password), safe="")
    netloc = f"{user}:{secret}@{host}"
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    return urlunparse(parsed._replace(netloc=netloc))


def redis_connect(
    redis_url: Optional[str] = None,
    *,
    decode_responses: bool = True,
    **kwargs: object,
):
    """``Redis.from_url`` on the database named by ``REDIS_URL``.

    Every client gets a connect timeout, a read timeout, and a health check, so
    a Redis that accepts and then stops answering cannot hang a caller forever.
    Pass ``socket_timeout=None`` for a reader that blocks longer than
    ``REDIS_SOCKET_TIMEOUT`` on purpose.
    """
    url = resolve_redis_url(redis_url)
    kwargs.setdefault("socket_connect_timeout", REDIS_CONNECT_TIMEOUT)
    kwargs.setdefault("socket_timeout", REDIS_SOCKET_TIMEOUT)
    kwargs.setdefault("health_check_interval", REDIS_HEALTH_CHECK_INTERVAL)
    return redis.Redis.from_url(url, decode_responses=decode_responses, **kwargs)


def dev_flush_mode_enabled() -> bool:
    """False by default; on only when ``DEV_FLUSH_MODE`` is explicitly truthy.

    Unset / empty → off. Explicit ``1`` / ``true`` / ``yes`` / ``on`` → on.
    Explicit ``0`` / ``false`` / ``no`` / ``off`` → off. Unknown values → off.
    """
    raw = (os.environ.get(ENV_DEV_FLUSH_MODE) or "").strip().lower()
    if not raw:
        return False
    if raw in _DEV_FLUSH_MODE_FALSEY:
        return False
    return raw in _DEV_FLUSH_MODE_TRUTHY


def flush_live_redis(redis_url: Optional[str] = None) -> None:
    """FLUSHDB the database named by ``REDIS_URL``.

    Canvas boot calls this when ``DEV_FLUSH_MODE`` is on (default off).
    ``python -m supervisor`` alone does not. Refuses the trace DB.
    """
    url = resolve_redis_url(redis_url)
    if redis_url_db(url) == TRACE_DB:
        raise ValueError(f"refusing to flush the trace DB (db {TRACE_DB})")
    client = redis_connect(url)
    try:
        client.flushdb()
    finally:
        client.close()


def running_nodes_key(unique_id: str) -> str:
    return f"{RUNNINGNODES_PREFIX}{unique_id}"


class SupervisorClient:
    def __init__(self, redis_url: Optional[str] = None) -> None:
        self.redis_url = resolve_redis_url(redis_url)
        self.redis = redis_connect(self.redis_url)

    def redis_ok(self) -> bool:
        try:
            return bool(self.redis.ping())
        except Exception:
            return False

    def backend_ok(self) -> bool:
        try:
            return self.redis.exists(SUPERVISOR_ALIVE_KEY) == 1
        except Exception:
            return False

    def launch_node(
        self,
        node_endpoint: str,
        parameters: "str | Mapping[str, str]" = "",
    ) -> str:
        """Fire-and-forget XADD to LAUNCHREQUEST. Returns stream entry id.

        ``parameters`` may be the graph values a node declared, in which case
        they cross the stream as a JSON object.
        """
        from samdesk_contracts.parameters import parameters_to_json

        payload = parameters if isinstance(parameters, str) else parameters_to_json(parameters)
        return self.redis.xadd(
            LAUNCHREQUEST_STREAM,
            {
                "node_endpoint": node_endpoint,
                "parameters": payload,
            },
            maxlen=CONTROL_STREAM_MAXLEN,
            approximate=True,
        )

    def kill_node(self, node_endpoint: str, unique_id: str) -> str:
        """Fire-and-forget XADD to KILLREQUEST. Returns stream entry id."""
        return self.redis.xadd(
            KILLREQUEST_STREAM,
            {
                "node_endpoint": node_endpoint,
                "unique_id": unique_id,
            },
            maxlen=CONTROL_STREAM_MAXLEN,
            approximate=True,
        )

    def list_running(self) -> list[dict[str, str]]:
        """Running nodes: live NODEHB keys, plus grace-window RUNNINGNODES."""
        from samdesk_contracts.node_runtime import (
            NODE_HEARTBEAT_PREFIX,
            is_reported_node_alive,
        )

        by_uid: dict[str, dict[str, str]] = {}
        for key in self.redis.scan_iter(match=f"{NODE_HEARTBEAT_PREFIX}*", count=100):
            hb = self.redis.hgetall(key) or {}
            if not hb:
                continue
            uid = (hb.get("unique_id") or "").strip()
            if not uid:
                text = str(key)
                if text.startswith(NODE_HEARTBEAT_PREFIX):
                    uid = text[len(NODE_HEARTBEAT_PREFIX) :]
            if not uid:
                continue
            stored = self.redis.hgetall(running_nodes_key(uid)) or {}
            entry = dict(stored)
            entry["unique_id"] = stored.get("unique_id") or uid
            node = (hb.get("node") or "").strip()
            if node:
                entry.setdefault("node_endpoint", node)
            if hb.get("pid"):
                entry["node_pid"] = hb["pid"]
                entry.setdefault("PID", hb["pid"])
            if hb.get("status"):
                entry.setdefault("status", hb["status"])
            by_uid[uid] = entry

        for key in self.redis.scan_iter(match=f"{RUNNINGNODES_PREFIX}*", count=100):
            data = self.redis.hgetall(key)
            if not data:
                continue
            uid = (data.get("unique_id") or "").strip()
            if not uid:
                text = str(key)
                if text.startswith(RUNNINGNODES_PREFIX):
                    uid = text[len(RUNNINGNODES_PREFIX) :]
            if not uid:
                continue
            if uid in by_uid:
                merged = dict(data)
                if by_uid[uid].get("node_pid"):
                    merged["node_pid"] = by_uid[uid]["node_pid"]
                by_uid[uid] = merged
                continue
            if is_reported_node_alive(data, self.redis):
                by_uid[uid] = data

        out = list(by_uid.values())
        out.sort(key=lambda d: (d.get("node_endpoint", ""), d.get("unique_id", "")))
        return out

    def get_running(self, unique_id: str) -> Optional[dict[str, str]]:
        data = self.redis.hgetall(running_nodes_key(unique_id))
        return data or None

    def kill_all_running(self) -> int:
        from samdesk_contracts.node_runtime import request_shutdown

        running = self.list_running()
        for entry in running:
            endpoint = entry.get("node_endpoint") or ""
            uid = entry.get("unique_id") or ""
            if uid:
                request_shutdown(self.redis, uid)
            if endpoint and uid:
                self.kill_node(endpoint, uid)
        return len(running)


def _canvas_root() -> Path:
    """Locate the canvas that owns this process — never another worktree's install."""
    from samdesk_contracts.paths import resolve_canvas_root

    return resolve_canvas_root()


def ensure_supervisor_running(
    *,
    timeout: float = 12.0,
    redis_url: Optional[str] = None,
) -> bool:
    """Spawn the Canvas-owned Supervisor BE if it is not already alive.

    Canvas launches ``python -m supervisor`` on startup. Redis holds the
    singleton flag so a second BE cannot start while one is alive.

    A new log session is created only when this function actually spawns a
    Supervisor. If one is already alive, the existing ``output/logs/CURRENT`` session
    is reused — canvas open does not rotate logs.
    """
    from samdesk_contracts.log_session import (
        attach_log_session,
        begin_log_session,
        session_log_path,
        update_current_session,
    )
    from samdesk_contracts.paths import (
        ENV_CANVAS_ROOT,
        ENV_LOGS_DIR,
        ENV_LOGS_ROOT,
        resolve_logs_root,
    )

    client = SupervisorClient(redis_url=redis_url)
    if client.backend_ok():
        try:
            attach_log_session()
        except Exception:
            pass
        return True

    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]

    from samdesk_contracts.discovery import apply_import_path

    apply_import_path()
    root = _canvas_root()
    session_dir = begin_log_session()
    log_path = session_log_path("supervisor")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_fh = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
    env = os.environ.copy()
    env[ENV_CANVAS_ROOT] = str(root)
    env[ENV_LOGS_DIR] = str(session_dir)
    # Child traces, perf, and ingress use the output home. SAMDESK_LOGS_DIR is the session.
    env[ENV_LOGS_ROOT] = str(resolve_logs_root())

    try:
        from datetime import datetime, timezone

        started = datetime.now(timezone.utc).isoformat()
        log_fh.write(f"--- supervisor spawn at {started} canvas={root} session={session_dir} ---\n")
        log_fh.flush()
        proc = subprocess.Popen(
            [sys.executable, "-u", "-m", "supervisor"],
            cwd=str(root),
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            text=True,
            creationflags=creationflags,
            env=env,
        )
        try:
            update_current_session(supervisor_pid=proc.pid)
        except Exception:
            pass
        log_fh.write(f"--- supervisor pid={proc.pid} ---\n")
        log_fh.flush()
    except Exception:
        _log.exception("Supervisor spawn failed")
        return False
    finally:
        # Child inherits the fd; close our copy so we do not leak handles.
        try:
            log_fh.close()
        except Exception:
            pass

    deadline = time.time() + timeout
    while time.time() < deadline:
        if client.backend_ok():
            return True
        time.sleep(0.25)
    return client.backend_ok()
