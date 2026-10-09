"""Host Redis port for this worktree. Standard library only.

``REDIS_PORT`` in the process environment wins, then the same key in the
worktree ``.env``, then 6379. Docker Compose reads that ``.env`` too.
"""

from __future__ import annotations

import os
from pathlib import Path

DEFAULT_REDIS_PORT = 6379
ENV_REDIS_PORT = "REDIS_PORT"


def _dotenv_path() -> Path:
    """Worktree ``.env`` next to ``SamDesk-Contracts/``."""
    return Path(__file__).resolve().parents[2] / ".env"


def _redis_port_from_dotenv() -> str:
    path = _dotenv_path()
    if not path.is_file():
        return ""
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() != ENV_REDIS_PORT:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        return value.strip()
    return ""


def redis_port() -> int:
    """Host port for this worktree's Redis."""
    raw = (os.environ.get(ENV_REDIS_PORT) or "").strip() or _redis_port_from_dotenv()
    if not raw:
        return DEFAULT_REDIS_PORT
    try:
        port = int(raw)
    except ValueError as exc:
        raise ValueError(f"REDIS_PORT must be an integer, got {raw!r}") from exc
    if not 1 <= port <= 65535:
        raise ValueError(f"REDIS_PORT must be between 1 and 65535, got {port}")
    return port


def redis_container_name(port: int) -> str:
    """Docker name for the Redis that publishes ``port`` on the host."""
    return f"samdesk-redis-{int(port)}"


def insights_container_name(port: int) -> str:
    return f"samdesk-redis-insight-{int(port)}"
