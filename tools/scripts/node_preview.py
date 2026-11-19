"""Render one catalog node on its own and write cropped PNGs an agent can read.

Run inside the container (Xvfb):

    docker compose exec canvas python scripts/node_preview.py GhAccessNode
    docker compose exec canvas python scripts/node_preview.py TicketDispatcher --state many --zoom 1 2

On a host with a display (or ``xvfb-run -a``):

    python scripts/node_preview.py GhAccessNode --state empty one long --zoom 1.0 2.0

In the container the preview window opens on the operator display (``:99``) for
about a second, so it shows briefly on the Selkies stream.

Writes ``preview/nodes/<name>_<state>_<zoom>.png``. States default to every
fixture the node offers (see ``preview_fixtures`` in ``tests/node_harness.py``);
nodes without fixtures render only ``empty``. ``CableMux`` is a harness
fixture (not a catalog node) that hosts one cable multiplexer.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
REPO = TOOLS.parent
sys.path.insert(0, str(REPO / "tests"))

import node_harness  # noqa: E402

DEFAULT_OUT = TOOLS / "preview" / "nodes"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("name", help="catalog name, e.g. GhAccessNode or TicketDispatcher")
    parser.add_argument(
        "--state",
        nargs="+",
        choices=node_harness.STATES,
        help="fixture states to render (default: all the node offers)",
    )
    parser.add_argument(
        "--zoom", nargs="+", type=float, default=list(node_harness.ZOOMS)
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)

    written: list[Path] = []
    with node_harness.NodeStage() as stage:
        offered = node_harness.available_states(args.name)
        states = args.state or offered
        for state in states:
            if state not in offered:
                print(f"skip {state}: {args.name} has no {state!r} fixture", file=sys.stderr)
                continue
            stage.host(args.name, state)
            for zoom in args.zoom:
                stage.set_zoom(zoom)
                path = node_harness.preview_path(args.out, args.name, state, zoom)
                written.append(stage.screenshot(path))
    for path in written:
        print(path)
    return 0 if written else 2


if __name__ == "__main__":
    raise SystemExit(main())
