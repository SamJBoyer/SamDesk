"""Which core package may import which.

    samdesk_contracts           no display, no other samdesk package
    samdesk_runtime             contracts only, no display (graph runners)
    samdesk_ui                  contracts
    samdesk_engine              contracts, ui
    samdesk_engine.supervisor   contracts and itself only (no Dear PyGui, no
                                ui, no canvas, no other part of the Engine),
                                so it runs headless inside or outside the Engine
    samdesk_canvas              everything above
    nodes                       contracts, ui (never the canvas or engine)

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

CORE = ("samdesk_contracts", "samdesk_runtime", "samdesk_ui", "samdesk_engine", "samdesk_canvas")

SUPERVISOR = SOURCE / "engine" / "samdesk_engine" / "supervisor"

FORBIDDEN = {
    SOURCE / "contracts": {
        "dearpygui",
        "samdesk_runtime",
        "samdesk_ui",
        "samdesk_engine",
        "samdesk_canvas",
    },
    SOURCE / "runtime": {"dearpygui", "samdesk_ui", "samdesk_engine", "samdesk_canvas"},
    SOURCE / "ui": {"samdesk_runtime", "samdesk_engine", "samdesk_canvas"},
    SOURCE / "engine": {"samdesk_canvas"},
    SUPERVISOR: {"dearpygui", "samdesk_ui", "samdesk_canvas"},
    SOURCE / "nodes": {"samdesk_engine", "samdesk_canvas"},
}


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            modules.add(node.module)
    return modules


def _imported_roots(path: Path) -> set[str]:
    return {name.split(".")[0] for name in _imported_modules(path)}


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


def test_runtime_imports_without_dear_pygui() -> None:
    """A graph runner imports the whole runtime with only contracts and runtime on its path."""
    import os

    code = (
        "import importlib, pkgutil, sys\n"
        "import samdesk_runtime\n"
        "for mod in pkgutil.walk_packages(samdesk_runtime.__path__, 'samdesk_runtime.'):\n"
        "    importlib.import_module(mod.name)\n"
        "leaked = sorted(m for m in sys.modules if m.split('.')[0] in "
        "{'dearpygui', 'samdesk_ui', 'samdesk_canvas', 'samdesk_engine'})\n"
        "print(','.join(leaked))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        env={
            "PYTHONPATH": os.pathsep.join([str(SOURCE / "contracts"), str(SOURCE / "runtime")]),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


def test_supervisor_imports_only_itself_from_the_engine() -> None:
    """``samdesk_engine.supervisor`` never reaches the Engine's Dear PyGui half."""
    bad = []
    for path in sorted(SUPERVISOR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        for name in _imported_modules(path):
            if name.split(".")[0] != "samdesk_engine":
                continue
            if name != "samdesk_engine.supervisor" and not name.startswith(
                "samdesk_engine.supervisor."
            ):
                bad.append(f"{path.relative_to(SOURCE)}: {name}")
    assert not bad, "supervisor imports the Engine:\n" + "\n".join(bad)


def test_supervisor_imports_without_dear_pygui() -> None:
    """Tests and headless callers import the Supervisor with no display stack."""
    code = (
        "import importlib, pkgutil, sys\n"
        "import samdesk_engine.supervisor as sup\n"
        "for mod in pkgutil.walk_packages(sup.__path__, 'samdesk_engine.supervisor.'):\n"
        "    importlib.import_module(mod.name)\n"
        "leaked = sorted(m for m in sys.modules if m.split('.')[0] in "
        "{'dearpygui', 'samdesk_ui', 'samdesk_canvas'} or m == 'samdesk_engine.engine')\n"
        "print(','.join(leaked))\n"
    )
    import os

    out = subprocess.run(
        [sys.executable, "-c", code],
        env={
            "PYTHONPATH": os.pathsep.join([str(SOURCE / "contracts"), str(SOURCE / "engine")]),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


def test_there_is_no_standalone_supervisor_package() -> None:
    assert not (SOURCE / "supervisor").exists()
