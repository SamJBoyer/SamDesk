"""Which core package may import which.

    samdesk_contracts   no display, no other samdesk package
    samdesk_ui          contracts
    samdesk_engine      contracts, ui
    samdesk_supervisor  contracts (a headless process: no Dear PyGui)
    samdesk_canvas      everything above
    nodes               contracts, ui (never the canvas, engine, or supervisor)

The scan reads every ``import`` / ``from`` statement, including ones inside
functions, so a lazy import cannot slip across a boundary.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parent.parent / "source"

CORE = ("samdesk_contracts", "samdesk_ui", "samdesk_engine", "samdesk_supervisor", "samdesk_canvas")

FORBIDDEN = {
    SOURCE / "contracts": {"dearpygui", "samdesk_ui", "samdesk_engine", "samdesk_supervisor", "samdesk_canvas"},
    SOURCE / "ui": {"samdesk_engine", "samdesk_supervisor", "samdesk_canvas"},
    SOURCE / "engine": {"samdesk_supervisor", "samdesk_canvas"},
    SOURCE / "supervisor": {"dearpygui", "samdesk_ui", "samdesk_engine", "samdesk_canvas"},
    SOURCE / "nodes": {"samdesk_engine", "samdesk_supervisor", "samdesk_canvas"},
}


def _imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            roots.add(node.module.split(".")[0])
    return roots


@pytest.mark.parametrize("tree", sorted(FORBIDDEN), ids=lambda p: p.name)
def test_no_package_imports_across_its_boundary(tree: Path) -> None:
    banned = FORBIDDEN[tree]
    bad = []
    for path in sorted(tree.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        crossed = _imported_roots(path) & banned
        if crossed:
            bad.append(f"{path.relative_to(SOURCE)}: {sorted(crossed)}")
    assert not bad, "boundary crossed:\n" + "\n".join(bad)


def test_contracts_import_without_dear_pygui() -> None:
    """A back-end process can import every contracts module with no display stack."""
    code = (
        "import importlib, pkgutil, sys\n"
        "import samdesk_contracts\n"
        "for mod in pkgutil.walk_packages(samdesk_contracts.__path__, 'samdesk_contracts.'):\n"
        "    importlib.import_module(mod.name)\n"
        "leaked = sorted(m for m in sys.modules if m.split('.')[0] in "
        "{'dearpygui', 'samdesk_ui', 'samdesk_canvas', 'samdesk_engine'})\n"
        "print(','.join(leaked))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        env={"PYTHONPATH": str(SOURCE / "contracts"), "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""
