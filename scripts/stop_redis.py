#!/usr/bin/env python3
"""Stop MegaDesk Docker Redis containers.

    conda activate MEGADESK
    python scripts/stop_redis.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = REPO_ROOT / "docker-compose.redis.yml"
CONTAINERS = ("megadesk-redis", "megadesk-redis-insight")


def main() -> int:
    if COMPOSE_FILE.is_file():
        result = subprocess.run(
            ["docker", "compose", "-f", str(COMPOSE_FILE), "down"],
            cwd=REPO_ROOT,
            check=False,
        )
        if result.returncode == 0:
            print("MegaDesk Redis stopped.")
            return 0

    stopped = 0
    for name in CONTAINERS:
        result = subprocess.run(
            ["docker", "rm", "-f", name],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            stopped += 1
            print(f"Removed {name}")

    if stopped:
        return 0

    print("No MegaDesk Redis containers were running.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
