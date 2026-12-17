"""Where the running checkout keeps its code and its ``output/``.

``source/`` holds one directory per core package (``contracts/``, ``runtime/``,
``ui/``, ``engine/``, ``canvas/``) plus ``nodes/``. The Supervisor is part of the Engine
package (``engine/samdesk_engine/supervisor/``). Its location is read from
this file, never from the working directory or from whichever package happens
to be importable, so a stale install cannot send back-ends or the logs to
another checkout. ``SAMDESK_SOURCE_ROOT``
overrides it (tests park a fake tree in a temp folder).

Traces, performance reports, and ingress live at the worktree ``output/``
(``resolve_logs_root``). Canvas session transcripts live in ``output/logs``
(``resolve_canvas_logs_root``).
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_SOURCE_ROOT = "SAMDESK_SOURCE_ROOT"
ENV_LOGS_ROOT = "SAMDESK_LOGS_ROOT"
ENV_LOGS_DIR = "SAMDESK_LOGS_DIR"
OUTPUT_DIRNAME = "output"
CANVAS_LOGS_DIRNAME = "logs"

# Directories under source/ that each hold exactly one samdesk_* package.
CORE_PACKAGE_DIRS = ("contracts", "runtime", "ui", "engine", "canvas")


def resolve_source_root() -> Path:
    """``source/``: the directory that holds ``nodes/`` and the core packages.

    ``SAMDESK_SOURCE_ROOT`` when set, otherwise two levels above this package.
    """
    env = (os.environ.get(ENV_SOURCE_ROOT) or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return Path(__file__).resolve().parents[2]


def core_package_dirs(source: Path | None = None) -> list[Path]:
    """The ``source/<part>`` directories that go on the import path, in order."""
    root = source or resolve_source_root()
    return [root / part for part in CORE_PACKAGE_DIRS]


def resolve_worktree_root() -> Path:
    """Checkout that owns ``output/``, ``graphs/``, and ``docs/``.

    Code lives in ``source/`` under that checkout. When the source tree is not
    in a directory named ``source``, that tree is the worktree.
    """
    source = resolve_source_root()
    if source.name == "source":
        return source.parent
    return source


def resolve_logs_root() -> Path:
    """``output/`` home (traces, perf, ingress, and the ``logs/`` folder).

    Order: ``SAMDESK_LOGS_ROOT``, then ``<worktree>/output``.
    """
    env = (os.environ.get(ENV_LOGS_ROOT) or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (resolve_worktree_root() / OUTPUT_DIRNAME).resolve()


def resolve_canvas_logs_root() -> Path:
    """``output/logs`` — ``CURRENT`` and one folder per Engine start."""
    return (resolve_logs_root() / CANVAS_LOGS_DIRNAME).resolve()
