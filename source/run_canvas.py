"""Launch the SamDesk canvas from the repo root.

Usage:
  python run_canvas.py
"""

from __future__ import annotations

import runpy
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
_CANVAS_DIR = _ROOT / "canvas"
# samdesk_engine is the package inside engine/.
_ENGINE_DIR = _ROOT / "engine"
_MAIN = _CANVAS_DIR / "main.py"


def main() -> None:
    if not _MAIN.is_file():
        raise SystemExit(f"Canvas entry point not found: {_MAIN}")
    # main.py imports `engine.*` / `panels.*` relative to canvas/ and
    # `samdesk_engine` from engine/.
    sys.path[:0] = [str(_CANVAS_DIR), str(_ENGINE_DIR)]
    runpy.run_path(str(_MAIN), run_name="__main__")


if __name__ == "__main__":
    main()
