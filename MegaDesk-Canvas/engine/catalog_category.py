"""Catalog category: node entries, then saved modules.

A module is a named group of notes stored as one JSON file. Browsing a
category lists nodes first and modules under them.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence
from uuid import uuid4

from megadesk_contracts.paths import resolve_worktree_root

log = logging.getLogger("megadesk.canvas")

ENV_MODULES_ROOT = "MEGADESK_MODULES_ROOT"
DEFAULT_CATEGORY = "catalog"
SECTION_NODES = "nodes"
SECTION_MODULES = "modules"
# Nodes are the first catalog area; modules render beneath them.
CATEGORY_SECTIONS = (SECTION_NODES, SECTION_MODULES)

_STEM_RE = re.compile(r"[^a-z0-9]+")
_STEM_MAX = 48


class ModuleError(Exception):
    """The module cannot be saved or reopened. The message fits the status line."""


@dataclass(frozen=True)
class Note:
    """One line of text inside a module. ``id`` stays out of the catalog UI."""

    id: str
    text: str


@dataclass(frozen=True)
class Module:
    """Notes saved together under one name."""

    name: str
    notes: tuple[Note, ...]


@dataclass(frozen=True)
class CategoryView:
    """What the catalog shows while a category is open."""

    name: str
    nodes: tuple[Any, ...]
    modules: tuple[Module, ...]

    @property
    def sections(self) -> tuple[str, ...]:
        return CATEGORY_SECTIONS


def modules_root() -> Path:
    """Directory of category folders. ``MEGADESK_MODULES_ROOT`` overrides the worktree."""
    env = (os.environ.get(ENV_MODULES_ROOT) or "").strip()
    if env:
        return Path(env).expanduser()
    return (resolve_worktree_root() / "Modules").resolve()


def safe_stem(value: str, *, empty: str) -> str:
    """Filesystem stem for a category or module name."""
    cleaned = _STEM_RE.sub("-", value.strip().casefold()).strip("-")[:_STEM_MAX]
    if not cleaned:
        raise ModuleError(empty)
    return cleaned


def module_stem(name: str) -> str:
    return safe_stem(name, empty="name a module")


def module_path(name: str, *, category: str = DEFAULT_CATEGORY) -> Path:
    """JSON file for ``name`` inside ``category``."""
    folder = safe_stem(category, empty="name a category")
    return modules_root() / folder / f"{module_stem(name)}.json"


def split_notes(text: str) -> list[str]:
    """Non-empty lines. Each line is one note in the group."""
    return [line.strip() for line in str(text).splitlines() if line.strip()]


def compose_category(
    name: str,
    nodes: Sequence[Any],
    modules: Sequence[Module],
) -> CategoryView:
    """Order a category's catalog areas: nodes, then modules."""
    title = name.strip()
    if not title:
        raise ModuleError("name a category")
    return CategoryView(name=title, nodes=tuple(nodes), modules=tuple(modules))


def browse_category(name: str, nodes: Sequence[Any]) -> CategoryView:
    """Open ``name``: discovered nodes first, saved modules beneath."""
    return compose_category(name, nodes, list_modules(name))


def list_modules(category: str = DEFAULT_CATEGORY) -> list[Module]:
    """Saved modules in ``category``, sorted by name."""
    folder = modules_root() / safe_stem(category, empty="name a category")
    if not folder.is_dir():
        return []
    found: list[Module] = []
    for path in sorted(folder.glob("*.json")):
        if not path.is_file():
            continue
        try:
            found.append(_read_module(path))
        except ModuleError:
            log.warning("skipping unreadable module %s", path.name)
    found.sort(key=lambda module: module.name.casefold())
    return found


def load_module(name: str, *, category: str = DEFAULT_CATEGORY) -> Module:
    """Reopen a saved module and the notes grouped inside it."""
    path = module_path(name, category=category)
    if not path.is_file():
        label = name.strip() or "module"
        raise ModuleError(f"no module {label}")
    return _read_module(path)


def save_module(
    name: str,
    notes: Sequence[str],
    *,
    category: str = DEFAULT_CATEGORY,
    previous: Module | None = None,
) -> Module:
    """Create or replace the module file for ``name``.

    Note ids are kept when the same text is saved again onto the same module.
    A different name writes a new file and leaves the previously open one.
    """
    display = name.strip()
    path = module_path(display, category=category)
    prior: tuple[Note, ...] = ()
    if path.is_file():
        try:
            prior = _read_module(path).notes
        except ModuleError:
            prior = ()
    elif previous is not None and module_stem(previous.name) == module_stem(display):
        prior = previous.notes
    module = Module(name=display, notes=_merge_notes(notes, prior))
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "name": module.name,
        "notes": [{"id": note.id, "text": note.text} for note in module.notes],
    }
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    return module


def _merge_notes(lines: Sequence[str], previous: Sequence[Note]) -> tuple[Note, ...]:
    pool = list(previous)
    chosen: list[Note] = []
    for line in lines:
        text = str(line).strip()
        if not text:
            continue
        match = next((note for note in pool if note.text == text), None)
        if match is not None:
            pool.remove(match)
            chosen.append(match)
        else:
            chosen.append(Note(id=uuid4().hex, text=text))
    return tuple(chosen)


def _read_module(path: Path) -> Module:
    label = path.name
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ModuleError(f"cannot read {label}") from exc
    try:
        document = json.loads(text or "{}")
    except json.JSONDecodeError as exc:
        raise ModuleError(f"{label} is not a module") from exc
    if not isinstance(document, dict):
        raise ModuleError(f"{label} is not a module")
    name = str(document.get("name") or "").strip()
    raw_notes = document.get("notes")
    if not name or not isinstance(raw_notes, list):
        raise ModuleError(f"{label} is not a module")
    notes: list[Note] = []
    for item in raw_notes:
        if not isinstance(item, dict):
            raise ModuleError(f"{label} is not a module")
        body = str(item.get("text") or "").strip()
        if not body:
            continue
        note_id = str(item.get("id") or "").strip() or uuid4().hex
        notes.append(Note(id=note_id, text=body))
    return Module(name=name, notes=tuple(notes))
