"""Attach to Redis via REDIS_URL or provision Docker Redis + Insights.

Connection standard: ``REDIS_URL`` (default ``redis://127.0.0.1:6379/0``).
Streams and hashes share the database named by that URL.
"""

from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from typing import Optional

import redis
from megadesk_contracts.supervisor_client import (
    DEFAULT_REDIS_URL,
    KILLREQUEST_STREAM,
    LAUNCHREQUEST_STREAM,
    SUPERVISOR_ALIVE_KEY,
    SUPERVISOR_SINGLETON_KEY,
    resolve_redis_url,
    redis_url_host_port,
    redis_connect,
)

REDIS_CONTAINER = "megadesk-redis"
INSIGHTS_CONTAINER = "megadesk-redis-insight"
INSIGHTS_PORT = 5540
ENV_REDIS_INSIGHT = "MEGADESK_REDIS_INSIGHT"
_INSIGHT_TRUTHY = frozenset({"1", "true", "yes", "on"})

ALIVE_TTL_SECONDS = 5
SINGLETON_TTL_SECONDS = 10

CONSUMER_GROUP = "supervisor"
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def ping_redis(redis_url: Optional[str] = None, timeout: float = 1.0) -> bool:
    """True when Redis answers. Always closes the probe client.

    ``socket_timeout`` matches ``socket_connect_timeout`` so a TCP connect
    that succeeds against a wedged server cannot hang the provision wait.
    """
    url = resolve_redis_url(redis_url)
    client = None
    try:
        client = redis_connect(
            url,
            decode_responses=False,
            socket_connect_timeout=timeout,
            socket_timeout=timeout,
        )
        return bool(client.ping())
    except Exception:
        return False
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def redis_insight_enabled() -> bool:
    """Redis Insight is opt-in; default does not publish port 5540."""
    raw = (os.environ.get(ENV_REDIS_INSIGHT) or "").strip().lower()
    return raw in _INSIGHT_TRUTHY


def _redis_publish_args(port: int) -> list[str]:
    """Docker publish args for a new Redis container (loopback only).

    ``--requirepass`` is only applied when *creating* a container and
    ``REDIS_PASSWORD`` is set. An already-running operator Redis is never
    rewritten. ``REDIS_URL`` must then include the password
    (``redis://:password@localhost:6379/0``).
    """
    args = ["-p", f"127.0.0.1:{int(port)}:6379"]
    password = (os.environ.get("REDIS_PASSWORD") or "").strip()
    if password:
        args.extend(["redis:7", "redis-server", "--requirepass", password])
    else:
        args.append("redis:7")
    return args


def _docker_available() -> bool:
    try:
        result = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return result.returncode == 0
    except Exception:
        return False


def _container_running(name: str) -> bool:
    result = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Running}}", name],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    return result.returncode == 0 and result.stdout.strip().lower() == "true"


def _ensure_container(name: str, run_args: list[str]) -> None:
    inspect = subprocess.run(
        ["docker", "inspect", name],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if inspect.returncode == 0:
        if not _container_running(name):
            subprocess.run(["docker", "start", name], check=True, capture_output=True, text=True)
        return
    subprocess.run(["docker", "run", "-d", "--name", name, *run_args], check=True, capture_output=True, text=True)


@dataclass
class RedisHandles:
    """One Redis client for the URL this process occupies."""

    client: redis.Redis
    redis_url: str = DEFAULT_REDIS_URL


def connect_handles(redis_url: Optional[str] = None) -> RedisHandles:
    url = resolve_redis_url(redis_url)
    return RedisHandles(
        client=redis_connect(url),
        redis_url=url,
    )


def provision_redis(redis_url: Optional[str] = None) -> RedisHandles:
    """Prefer existing Redis at REDIS_URL; otherwise start Docker Redis.

    Docker auto-provision only runs when the URL host is loopback. Published
    ports bind ``127.0.0.1`` only. Redis Insight starts only when
    ``MEGADESK_REDIS_INSIGHT=1``.
    """
    url = resolve_redis_url(redis_url)
    if ping_redis(url):
        return connect_handles(url)

    host, port = redis_url_host_port(url)
    if host not in _LOOPBACK_HOSTS:
        raise RuntimeError(
            f"Redis is not reachable at {url}. "
            "Start Redis or set REDIS_URL to a reachable server."
        )

    if not _docker_available():
        raise RuntimeError(
            f"Redis is not reachable at {url} and Docker is unavailable. "
            "Start Redis locally, install/start Docker, or set REDIS_URL."
        )

    _ensure_container(REDIS_CONTAINER, _redis_publish_args(port))
    if redis_insight_enabled():
        _ensure_container(
            INSIGHTS_CONTAINER,
            [
                "-p",
                f"127.0.0.1:{INSIGHTS_PORT}:5540",
                "redis/redisinsight:latest",
            ],
        )

    deadline = time.time() + 30
    while time.time() < deadline:
        if ping_redis(url):
            return connect_handles(url)
        time.sleep(0.5)

    raise RuntimeError(f"Docker Redis started but {url} never became reachable")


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
