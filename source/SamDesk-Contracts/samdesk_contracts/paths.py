"""Resolve the SamDesk-Canvas root and worktree ``output/`` of the *running* process.

Supervisor cwd follows the canvas that launched this process. Traces, performance
reports, and ingress live at the worktree ``output/`` (``resolve_logs_root``).
Canvas session transcripts live in ``output/logs`` (``resolve_canvas_logs_root``).
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_CANVAS_ROOT = "SAMDESK_CANVAS_ROOT"
ENV_LOGS_ROOT = "SAMDESK_LOGS_ROOT"
ENV_LOGS_DIR = "SAMDESK_LOGS_DIR"
OUTPUT_DIRNAME = "output"
CANVAS_LOGS_DIRNAME = "logs"


def _looks_like_canvas(path: Path) -> bool:
    return (path / "supervisor").is_dir() and (path / "main.py").is_file()


def resolve_canvas_root() -> Path:
    """Directory that owns ``python -m supervisor``.

    Order: ``SAMDESK_CANVAS_ROOT``, then cwd if it is a canvas, then the
    imported ``supervisor`` package, then the contracts-sibling fallback.
    Session transcripts live under the worktree ``output/logs`` (see
    ``resolve_canvas_logs_root``), not inside this directory.
    """
    env = (os.environ.get(ENV_CANVAS_ROOT) or "").strip()
    if env:
        return Path(env).expanduser().resolve()

    cwd = Path.cwd()
    if _looks_like_canvas(cwd):
        return cwd.resolve()
    if cwd.name == "SamDesk-Canvas" and (cwd / "supervisor").is_dir():
        return cwd.resolve()

    try:
        import supervisor

        imported = Path(supervisor.__file__).resolve().parent.parent
        if _looks_like_canvas(imported):
            return imported
    except Exception:
        pass

    sibling = Path(__file__).resolve().parents[2] / "SamDesk-Canvas"
    return sibling.resolve()


def resolve_source_root() -> Path:
    """Directory that holds ``nodes/``, ``SamDesk-Canvas/``, and ``SamDesk-Contracts/``.

    That directory is ``source/`` in this checkout. A canvas parked directly
    in a temporary worktree (tests) uses that worktree instead.
    """
    return resolve_canvas_root().parent


def resolve_worktree_root() -> Path:
    """Checkout that owns ``output/``, ``graphs/``, and ``docs/``.

    Code lives in ``source/`` under that checkout. When the canvas is not
    inside a directory named ``source``, the canvas parent is the worktree.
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
    """``output/logs`` — ``CURRENT`` and one folder per Supervisor generation."""
    return (resolve_logs_root() / CANVAS_LOGS_DIRNAME).resolve()
