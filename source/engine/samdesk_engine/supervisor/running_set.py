"""The running set: the graphs the Supervisor starts at Engine boot.

A plain text file, ``graphs/RUNNING`` beside the graph files: one graph name
(file stem) per line, sorted. Blank lines and lines starting with ``#`` are
ignored, and so is a name ``protocol.check_graph`` refuses (with a warning).
Writes go to a temp file in the same directory and replace the file, so a
crash leaves the previous set.

Only ``RUNNER:LIFECYCLE`` changes it (``start`` adds, ``stop`` removes); an
Engine shutdown does not, which is how the set survives a restart. Redis holds
a mirror, ``RUNNER:GRAPHS``, rebuilt from this file at boot and deleted at
shutdown (``runners.RunnerManager``). The file is local runtime state, like
``graphs/CURRENT``, and is gitignored.

Where the graphs live: ``SAMDESK_GRAPHS_ROOT`` when set, else ``graphs/`` in
the worktree (the same rule as the canvas's ``graph_model.graphs_dir``; the
Supervisor may not import the canvas). ``SAMDESK_RUNNING_FILE`` overrides the
file alone (tests fence it so a developer's set never starts runners there).
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Iterable, Optional

from samdesk_contracts.paths import resolve_worktree_root
from samdesk_contracts.runner.protocol import ProtocolError, check_graph

log = logging.getLogger("samdesk.supervisor")

ENV_GRAPHS_ROOT = "SAMDESK_GRAPHS_ROOT"
ENV_RUNNING_FILE = "SAMDESK_RUNNING_FILE"
RUNNING_FILENAME = "RUNNING"
GRAPH_SUFFIX = ".json"


def default_graphs_dir() -> Path:
    env = (os.environ.get(ENV_GRAPHS_ROOT) or "").strip()
    if env:
        return Path(env).expanduser()
    return resolve_worktree_root() / "graphs"


def default_running_file(graphs_dir: Optional[Path] = None) -> Path:
    env = (os.environ.get(ENV_RUNNING_FILE) or "").strip()
    if env:
        return Path(env).expanduser()
    return Path(graphs_dir or default_graphs_dir()) / RUNNING_FILENAME


def graph_file(graphs_dir: Path, graph: str) -> Path:
    return Path(graphs_dir) / f"{check_graph(graph)}{GRAPH_SUFFIX}"


def parse_running(text: str) -> list[str]:
    names: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            name = check_graph(line)
        except ProtocolError as exc:
            log.warning("Running set: skipping %r (%s)", line, exc.detail)
            continue
        if name not in names:
            names.append(name)
    return sorted(names)


class RunningSet:
    """The file, read once and then kept in memory. Thread-safe."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._names: set[str] = set()

    def load(self) -> list[str]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = ""
        except OSError as exc:
            log.error("Running set %s unreadable: %s; starting no graphs", self.path, exc)
            text = ""
        names = parse_running(text)
        with self._lock:
            self._names = set(names)
        return names

    def names(self) -> list[str]:
        with self._lock:
            return sorted(self._names)

    def __contains__(self, graph: object) -> bool:
        with self._lock:
            return graph in self._names

    def add(self, graph: str) -> bool:
        """Add and persist. True when the set changed."""
        graph = check_graph(graph)
        with self._lock:
            if graph in self._names:
                return False
            self._names.add(graph)
            self._write(self._names)
            return True

    def remove(self, graph: str) -> bool:
        """Remove and persist. True when the set changed."""
        with self._lock:
            if graph not in self._names:
                return False
            self._names.discard(graph)
            self._write(self._names)
            return True

    def _write(self, names: Iterable[str]) -> None:
        body = "".join(f"{name}\n" for name in sorted(names))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, self.path)
