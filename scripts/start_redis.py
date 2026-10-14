#!/usr/bin/env python3
"""Start SamDesk Redis in Docker (127.0.0.1:6379).

    python scripts/start_redis.py

Uses the ``redis`` service in docker-compose.yml when Docker Compose is
available; otherwise falls back to the same provision path the Canvas
Supervisor uses. Does not start the Canvas / Selkies service.
Set SAMDESK_REDIS_INSIGHT=1 to also start Redis Insight on :5540.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"
# `supervisor` lives in SamDesk-Canvas and imports `samdesk_contracts` from
# SamDesk-Contracts. Neither is installed; both have to be importable first.
sys.path[:0] = [
    str(REPO_ROOT / "SamDesk-Canvas"),
    str(REPO_ROOT / "SamDesk-Contracts"),
]
_INSIGHT_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _insight_enabled() -> bool:
    raw = (os.environ.get("SAMDESK_REDIS_INSIGHT") or "").strip().lower()
    return raw in _INSIGHT_TRUTHY


def _docker_ok() -> bool:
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


def _compose_up() -> bool:
    if not COMPOSE_FILE.is_file():
        return False
    args = ["docker", "compose", "-f", str(COMPOSE_FILE), "up", "-d", "redis"]
    if _insight_enabled():
        args = [
            "docker",
            "compose",
            "-f",
            str(COMPOSE_FILE),
            "--profile",
            "insight",
            "up",
            "-d",
            "redis",
            "redis-insight",
        ]
    result = subprocess.run(args, cwd=REPO_ROOT, check=False)
    return result.returncode == 0


def main() -> int:
    from supervisor.redis_provision import ping_redis, provision_redis, resolve_redis_url

    url = resolve_redis_url()
    if ping_redis(url):
        print(f"Redis already reachable at {url}")
        return 0

    password = (os.environ.get("REDIS_PASSWORD") or "").strip()
    if password:
        print("REDIS_PASSWORD is set — using supervisor Docker provision (requirepass).")
        provision_redis(url)
        print(f"Redis ready at {url}")
        return 0

    if not _docker_ok():
        print(
            "Docker is not available. Install/start Docker Desktop or run Redis locally.",
            file=sys.stderr,
        )
        return 1

    if _compose_up():
        deadline = time.time() + 30
        while time.time() < deadline:
            if ping_redis(url):
                print(f"Redis ready at {url}")
                if _insight_enabled():
                    print("Redis Insight: http://127.0.0.1:5540")
                return 0
            time.sleep(0.5)
        print(f"Redis container started but {url} never became reachable.", file=sys.stderr)
        return 1

    print("docker compose failed — falling back to supervisor provision.")
    provision_redis(url)
    print(f"Redis ready at {url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
