"""Resolve the SamDesk-Canvas root and worktree ``metrics/`` of the *running* process.

Supervisor cwd follows the canvas that launched this process. Session transcripts,
traces, and performance reports live at the worktree ``metrics/``
(``resolve_logs_root``), never another checkout.
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_CANVAS_ROOT = "SAMDESK_CANVAS_ROOT"
ENV_LOGS_ROOT = "SAMDESK_LOGS_ROOT"
ENV_LOGS_DIR = "SAMDESK_LOGS_DIR"
METRICS_DIRNAME = "metrics"


def _looks_like_canvas(path: Path) -> bool:
    return (path / "supervisor").is_dir() and (path / "main.py").is_file()


def resolve_canvas_root() -> Path:
    """Directory that owns ``python -m supervisor``.

    Order: ``SAMDESK_CANVAS_ROOT``, then cwd if it is a canvas, then the
    imported ``supervisor`` package, then the contracts-sibling fallback.
    Session transcripts live under the worktree ``metrics/`` (see
    ``resolve_logs_root``), not inside this directory.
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
    """Checkout that owns ``metrics/``, ``graphs/``, and ``docs/``.

    Code lives in ``source/`` under that checkout. When the canvas is not
    inside a directory named ``source``, the canvas parent is the worktree.
    """
    source = resolve_source_root()
    if source.name == "source":
        return source.parent
    return source


def resolve_logs_root() -> Path:
    """``metrics/`` home (CURRENT, session logs, traces, perf), not one session.

    Order: ``SAMDESK_LOGS_ROOT``, then ``<worktree>/metrics``.
    """
    env = (os.environ.get(ENV_LOGS_ROOT) or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (resolve_worktree_root() / METRICS_DIRNAME).resolve()


INGRESS_DIRNAME = "ingress"
PULL_REQUESTS_FILENAME = "pull-requests.jsonl"


def pull_requests_path() -> Path:
    """``metrics/ingress/pull-requests.jsonl``.

    Signed ``pull_request`` deliveries are appended here, beside the session
    folders, so a canvas restart does not rotate them. The host ingress writes
    the file. The canvas reads it.
    """
    return resolve_logs_root() / INGRESS_DIRNAME / PULL_REQUESTS_FILENAME
