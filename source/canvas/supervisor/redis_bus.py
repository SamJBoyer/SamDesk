"""Connect to the Redis the container started, and hold the supervisor lock.

The Canvas entrypoint starts ``redis-server``. This module only connects.
Connection standard: ``REDIS_URL`` (default ``redis://127.0.0.1:6379/0``).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

import redis
from samdesk_contracts.supervisor_client import (
    DEFAULT_REDIS_URL,
    KILLREQUEST_STREAM,
    LAUNCHREQUEST_STREAM,
    SUPERVISOR_ALIVE_KEY,
    SUPERVISOR_SINGLETON_KEY,
    resolve_redis_url,
    redis_connect,
)

ALIVE_TTL_SECONDS = 5
SINGLETON_TTL_SECONDS = 10

CONSUMER_GROUP = "supervisor"


@dataclass
class RedisHandles:
    """One Redis client for the URL this process occupies."""

    client: redis.Redis
    redis_url: str = DEFAULT_REDIS_URL


def connect_handles(redis_url: Optional[str] = None) -> RedisHandles:
    """Connect to Redis at ``REDIS_URL``. Does not start a server."""
    url = resolve_redis_url(redis_url)
    client = redis_connect(url, socket_connect_timeout=2)
    try:
        client.ping()
    except Exception as exc:
        raise RuntimeError(
            f"Redis is not reachable at {url}. "
            "The Canvas container starts redis-server before the supervisor."
        ) from exc
    return RedisHandles(client=client, redis_url=url)


def mark_supervisor_alive(client: redis.Redis, ttl: int = ALIVE_TTL_SECONDS) -> None:
    client.set(SUPERVISOR_ALIVE_KEY, "1", ex=ttl)


def clear_supervisor_alive(client: Optional[redis.Redis]) -> None:
    if client is None:
        return
    try:
        client.delete(SUPERVISOR_ALIVE_KEY)
    except Exception:
        pass


def is_supervisor_alive(client: Optional[redis.Redis] = None) -> bool:
    try:
        c = client or redis_connect()
        return c.exists(SUPERVISOR_ALIVE_KEY) == 1
    except Exception:
        return False


def acquire_supervisor_singleton(
    client: redis.Redis,
    *,
    owner: Optional[str] = None,
    ttl: int = SINGLETON_TTL_SECONDS,
) -> bool:
    """Claim the supervisor singleton. Only one BE may hold it.

    If the key exists but the alive heartbeat is gone, the lock is treated as
    stale and stolen (crash recovery).
    """
    token = owner or str(os.getpid())
    if client.set(SUPERVISOR_SINGLETON_KEY, token, nx=True, ex=ttl):
        return True
    if is_supervisor_alive(client):
        return False
    # Stale lock — previous supervisor died without clearing.
    client.set(SUPERVISOR_SINGLETON_KEY, token, ex=ttl)
    return True


def refresh_supervisor_singleton(
    client: redis.Redis,
    *,
    owner: Optional[str] = None,
    ttl: int = SINGLETON_TTL_SECONDS,
) -> bool:
    """Refresh singleton TTL if we still own it. Returns False if ownership lost."""
    token = owner or str(os.getpid())
    current = client.get(SUPERVISOR_SINGLETON_KEY)
    if current is None:
        return bool(client.set(SUPERVISOR_SINGLETON_KEY, token, nx=True, ex=ttl))
    if current != token:
        return False
    client.expire(SUPERVISOR_SINGLETON_KEY, ttl)
    return True


def release_supervisor_singleton(
    client: Optional[redis.Redis],
    *,
    owner: Optional[str] = None,
) -> None:
    if client is None:
        return
    token = owner or str(os.getpid())
    try:
        current = client.get(SUPERVISOR_SINGLETON_KEY)
        if current == token:
            client.delete(SUPERVISOR_SINGLETON_KEY)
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
