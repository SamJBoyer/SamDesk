#!/usr/bin/env python3
"""Stop the operator stack (Canvas + Redis + Selkies).

    python scripts/down.py

Does not kill host PIDs. Redis volume data is kept.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "source"
COMPOSE_FILE = SOURCE_ROOT / "docker-compose.yml"


def main() -> int:
    if not COMPOSE_FILE.is_file():
        print(f"error: missing {COMPOSE_FILE}", file=sys.stderr)
        return 1

    result = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "down"],
        cwd=SOURCE_ROOT,
        check=False,
    )
    if result.returncode != 0:
        print("error: docker compose down failed", file=sys.stderr)
        return result.returncode
    print("operator stack is down")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
