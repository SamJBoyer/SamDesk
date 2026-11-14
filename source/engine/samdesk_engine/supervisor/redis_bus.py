"""Redis plumbing for the in-process Supervisor: connect, consumer groups, the lock.

The Canvas entrypoint starts ``redis-server``. This module only connects.
Connection standard: ``REDIS_URL`` (default ``redis://127.0.0.1:6379/0``).

The lock is ``SUPERVISOR:SINGLETON``. Its value is the owner token
``<host>:<pid>:<nonce>`` of the Engine process that runs the Supervisor, with a
short TTL the heartbeat refreshes. ``SUPERVISOR:ALIVE`` carries the same token
and is written in the same step, so there is no window where the lock exists
and ALIVE does not. Refresh and release compare the token first (one Lua
call), so an Engine never extends or deletes a lock another Engine holds.

The heartbeat uses ``heartbeat_lock``: when the lock simply expired (a Redis
outage longer than the TTL, laptop sleep, a debugger pause) and nobody else
took it, the same token takes it back in the same Lua call, ALIVE included.
Only another token on the lock is a takeover.
"""

from __future__ import annotations

import os
import socket
import uuid
from dataclasses import dataclass
from typing import Optional

import redis
from samdesk_contracts.node_runtime import pid_is_alive
from samdesk_contracts.supervisor_client import (
    DEFAULT_REDIS_URL,
    KILLREQUEST_STREAM,
    LAUNCHREQUEST_STREAM,
    SUPERVISOR_ALIVE_KEY,
    SUPERVISOR_SINGLETON_KEY,
    redis_connect,
    resolve_redis_url,
)

ALIVE_TTL_SECONDS = 5
LOCK_TTL_SECONDS = 10

CONSUMER_GROUP = "supervisor"

# Tokens Supervisors in this process currently hold, so a second Supervisor in
# the same process (tests, a restart from the panel) can tell a live sibling
# from an earlier generation that never released.
_HELD_HERE: set[str] = set()

# KEYS: lock, alive. ARGV: token, lock ttl, alive ttl.
# Take a free lock and write ALIVE in the same step. Returns false when taken,
# else the token that holds the lock.
_ACQUIRE = """
if redis.call('SET', KEYS[1], ARGV[1], 'NX', 'EX', tonumber(ARGV[2])) then
  redis.call('SET', KEYS[2], ARGV[1], 'EX', tonumber(ARGV[3]))
  return false
end
return redis.call('GET', KEYS[1])
"""

# KEYS: lock, alive. ARGV: token, lock ttl, alive ttl.
# Extend both keys only while the lock still holds this token.
_REFRESH = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
  redis.call('SET', KEYS[2], ARGV[1], 'EX', tonumber(ARGV[3]))
  return 1
end
return 0
"""

# KEYS: lock, alive. ARGV: token, lock ttl, alive ttl.
# Heartbeat: extend while ours (1); take back an absent lock with the same
# token (2); otherwise return the token that holds it now.
_HEARTBEAT = """
local cur = redis.call('GET', KEYS[1])
if cur == ARGV[1] then
  redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
  redis.call('SET', KEYS[2], ARGV[1], 'EX', tonumber(ARGV[3]))
  return 1
end
if not cur then
  redis.call('SET', KEYS[1], ARGV[1], 'EX', tonumber(ARGV[2]))
  redis.call('SET', KEYS[2], ARGV[1], 'EX', tonumber(ARGV[3]))
  return 2
end
return cur
"""

# Results of ``heartbeat_lock``.
LOCK_HELD = "held"
LOCK_REACQUIRED = "reacquired"
LOCK_TAKEN = "taken"

# KEYS: lock, alive. ARGV: token. Delete each key only if it still holds it.
_RELEASE = """
local n = 0
if redis.call('GET', KEYS[1]) == ARGV[1] then n = n + redis.call('DEL', KEYS[1]) end
if redis.call('GET', KEYS[2]) == ARGV[1] then n = n + redis.call('DEL', KEYS[2]) end
return n
"""

# KEYS: lock, alive. ARGV: expected old token, new token, lock ttl, alive ttl.
_STEAL = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  redis.call('SET', KEYS[1], ARGV[2], 'EX', tonumber(ARGV[3]))
  redis.call('SET', KEYS[2], ARGV[2], 'EX', tonumber(ARGV[4]))
  return 1
end
return 0
"""


@dataclass
class RedisHandles:
    """One Redis client for the URL this process occupies."""

    client: redis.Redis
    redis_url: str = DEFAULT_REDIS_URL


def connect_handles(redis_url: Optional[str] = None) -> RedisHandles:
    """Connect to Redis at ``REDIS_URL``. Does not start a server."""
    url = resolve_redis_url(redis_url)
    client = redis_connect(url)
    try:
        client.ping()
    except Exception as exc:
        raise RuntimeError(
            f"Redis is not reachable at {url}. "
            "The Canvas container starts redis-server before the Engine."
        ) from exc
    return RedisHandles(client=client, redis_url=url)


def this_host() -> str:
    return socket.gethostname() or "unknown-host"


def owner_token() -> str:
    """``<host>:<pid>:<nonce>`` for this process. The nonce tells two Supervisor
    generations in one process apart."""
    return f"{this_host()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def parse_owner(token: object) -> tuple[str, int]:
    """``(host, pid)`` from an owner token; ``("", 0)`` when it does not parse."""
    text = str(token or "")
    parts = text.rsplit(":", 2)
    if len(parts) != 3:
        return "", 0
    host, pid, _nonce = parts
    try:
        return host, int(pid)
    except ValueError:
        return host, 0


def owner_is_dead_here(token: object) -> bool:
    """True when ``token`` names a process on this host that no longer runs.

    A lock written from another host (the container vs the desktop) cannot be
    checked by pid, so it is never called dead here; it expires on its TTL.
    """
    host, pid = parse_owner(token)
    if not host or host != this_host() or pid <= 0:
        return False
    if pid == os.getpid():
        # This process: dead unless a live Supervisor here still holds it.
        return str(token) not in _HELD_HERE
    return not pid_is_alive(pid)


def lock_holder(client: redis.Redis) -> Optional[str]:
    try:
        value = client.get(SUPERVISOR_SINGLETON_KEY)
    except Exception:
        return None
    return str(value) if value else None


def acquire_lock(
    client: redis.Redis,
    owner: str,
    *,
    lock_ttl: int = LOCK_TTL_SECONDS,
    alive_ttl: int = ALIVE_TTL_SECONDS,
) -> tuple[bool, Optional[str]]:
    """Take the Supervisor lock. Returns ``(acquired, holder)``.

    ``holder`` is the token found on the lock when another owner keeps it.
    A lock whose owner is a dead process on this host is taken over with a
    compare-and-set, so a canvas that died uncleanly does not block the next
    one for the TTL.
    """
    holder = client.eval(
        _ACQUIRE,
        2,
        SUPERVISOR_SINGLETON_KEY,
        SUPERVISOR_ALIVE_KEY,
        owner,
        lock_ttl,
        alive_ttl,
    )
    if not holder:
        _HELD_HERE.add(owner)
        return True, None
    holder = str(holder)
    if owner_is_dead_here(holder):
        stolen = client.eval(
            _STEAL,
            2,
            SUPERVISOR_SINGLETON_KEY,
            SUPERVISOR_ALIVE_KEY,
            holder,
            owner,
            lock_ttl,
            alive_ttl,
        )
        if stolen:
            _HELD_HERE.add(owner)
            return True, holder
        return False, lock_holder(client)
    return False, holder


def refresh_lock(
    client: redis.Redis,
    owner: str,
    *,
    lock_ttl: int = LOCK_TTL_SECONDS,
    alive_ttl: int = ALIVE_TTL_SECONDS,
) -> bool:
    """Extend the lock and ALIVE while ``owner`` still holds the lock."""
    held = bool(
        client.eval(
            _REFRESH,
            2,
            SUPERVISOR_SINGLETON_KEY,
            SUPERVISOR_ALIVE_KEY,
            owner,
            lock_ttl,
            alive_ttl,
        )
    )
    if not held:
        _HELD_HERE.discard(owner)
    return held


def heartbeat_lock(
    client: redis.Redis,
    owner: str,
    *,
    lock_ttl: int = LOCK_TTL_SECONDS,
    alive_ttl: int = ALIVE_TTL_SECONDS,
) -> tuple[str, Optional[str]]:
    """One heartbeat. Returns ``(status, holder)``.

    ``LOCK_HELD``: still ours, both keys extended. ``LOCK_REACQUIRED``: the
    lock had expired with no other owner; ``owner`` holds it again and ALIVE
    is rewritten (one Lua call, so no rival can slip in between).
    ``LOCK_TAKEN``: another token holds it; ``holder`` is that token.
    Redis errors propagate, so the caller can retry on its next beat.
    """
    result = client.eval(
        _HEARTBEAT,
        2,
        SUPERVISOR_SINGLETON_KEY,
        SUPERVISOR_ALIVE_KEY,
        owner,
        lock_ttl,
        alive_ttl,
    )
    if result == 1:
        _HELD_HERE.add(owner)
        return LOCK_HELD, owner
    if result == 2:
        _HELD_HERE.add(owner)
        return LOCK_REACQUIRED, owner
    _HELD_HERE.discard(owner)
    return LOCK_TAKEN, str(result) if result else None


def release_lock(client: Optional[redis.Redis], owner: str) -> None:
    """Delete the lock and ALIVE, each only if it still holds ``owner``."""
    _HELD_HERE.discard(owner)
    if client is None:
        return
    try:
        client.eval(_RELEASE, 2, SUPERVISOR_SINGLETON_KEY, SUPERVISOR_ALIVE_KEY, owner)
    except Exception:
        pass


def ensure_consumer_groups(client: redis.Redis) -> None:
    """Create LAUNCHREQUEST / KILLREQUEST consumer groups if missing."""
    for stream in (LAUNCHREQUEST_STREAM, KILLREQUEST_STREAM):
        try:
            client.xgroup_create(stream, CONSUMER_GROUP, id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise
