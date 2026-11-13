"""Launch the SamDesk canvas from a checkout without installing anything.

Usage:
  python source/run_canvas.py
"""

from __future__ import annotations

import sys
from pathlib import Path

_SOURCE = Path(__file__).resolve().parent


def main() -> None:
    # contracts/ first: apply_import_path() lives there and adds the rest
    # (ui/, engine/, canvas/, supervisor/, every node) for this process and
    # the children it spawns.
    sys.path.insert(0, str(_SOURCE / "contracts"))
    from samdesk_contracts.discovery import apply_import_path

    apply_import_path()
    from samdesk_canvas.main import main as canvas_main

    canvas_main()


if __name__ == "__main__":
    main()
