"""Modules: groups of nodes saved as a unit and dropped back onto the board.

A module file is a graph document — ``members`` (positions relative to the
group's top-left) plus the ``connections`` between them — with a ``name``.
Modules live in ``modules/`` under the graphs home, so the graph bar, which
only lists the top level, never offers one as a graph. Saving one replaces
the file from a temp sibling, the same way a graph save does.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional

from samdesk_canvas.board.graph_model import (
    GRAPH_SUFFIX,
    GraphDocument,
    _atomic_write_json,
    graphs_dir,
    read_graph_document,
)

MODULES_DIRNAME = "modules"
MODULE_PREFIX = "module:"


def modules_dir() -> Path:
    return graphs_dir() / MODULES_DIRNAME


def available_modules(directory: Optional[Path] = None) -> list[Path]:
    """Every module file, alphabetically."""
    root = Path(directory) if directory else modules_dir()
    try:
        return sorted(p for p in root.glob(f"*{GRAPH_SUFFIX}") if p.is_file())
    except OSError:
        return []


def module_path(name: str, directory: Optional[Path] = None) -> Path:
    root = Path(directory) if directory else modules_dir()
    return root / f"{Path(str(name).strip()).stem or 'module'}{GRAPH_SUFFIX}"


def next_module_name(directory: Optional[Path] = None) -> str:
    """``module-N`` with the lowest N not already on disk."""
    taken = {p.stem for p in available_modules(directory)}
    index = 1
    while f"module-{index}" in taken:
        index += 1
    return f"module-{index}"


def save_module(
    name: str, document: Mapping[str, Any], directory: Optional[Path] = None
) -> Path:
    path = module_path(name, directory)
    payload = {"name": path.stem, **dict(document)}
    _atomic_write_json(path, payload)
    return path


def read_module(path: Any) -> GraphDocument:
    """Validate a module file. Raises ``GraphError`` like a graph file does."""
    return read_graph_document(path)


def module_key(path: Path) -> str:
    return f"{MODULE_PREFIX}{Path(path).stem}"


def parse_module_key(key: str) -> Optional[Path]:
    if not key.startswith(MODULE_PREFIX):
        return None
    return module_path(key[len(MODULE_PREFIX) :])
