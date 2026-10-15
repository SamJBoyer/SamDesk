#!/usr/bin/env python3
"""Build and start the operator stack (Canvas + Selkies).

Redis is ``redis-server`` inside the canvas container, not a compose service.

    python scripts/up.py

Then open http://127.0.0.1:8082. ``--build`` refreshes the image when
requirements or the base image change. Node source is the bind-mounted
worktree, so adding a node does not require a rebuild.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"
CANVAS_URL = "http://127.0.0.1:8082"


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


def _wait_for_canvas(timeout: float = 90.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", 8082), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.5)
    return False


def main() -> int:
    if not COMPOSE_FILE.is_file():
        print(f"error: missing {COMPOSE_FILE}", file=sys.stderr)
        return 1
    if not _docker_ok():
        print(
            "Docker is not available. Install/start Docker Desktop.",
            file=sys.stderr,
        )
        return 1

    result = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "up", "--build", "-d"],
        cwd=REPO_ROOT,
        check=False,
    )
    if result.returncode != 0:
        print("error: docker compose up --build failed", file=sys.stderr)
        return result.returncode

    if _wait_for_canvas():
        print(f"Canvas ready at {CANVAS_URL}")
        return 0

    print(
        f"stack started but {CANVAS_URL} never became reachable.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
