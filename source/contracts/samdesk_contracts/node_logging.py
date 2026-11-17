"""Shared BE/FE logging setup for SamDesk nodes."""

from __future__ import annotations

import logging
import os
import threading
from typing import Optional

from samdesk_contracts.node_runtime import ENV_LOG_PATH, ENV_NODE, ENV_UNIQUE_ID
from samdesk_contracts.secrets import redact_log_handlers

# Last FE failure written for each hosted node. The key is the type label
# plus that node's tag, so two Git nodes do not share one memory. A poll
# that keeps failing the same way must not fill canvas.md; a different
# message, or the same one after clear_fe_error for that tag, is written
# again. A healthy sibling's clear does not re-arm the failing node.
_last_fe_error: dict[tuple[str, str], str] = {}
_fe_error_lock = threading.Lock()


def configure_node_logging(name: Optional[str] = None) -> logging.Logger:
    """Configure stderr logging for a node process.

    When launched by Supervisor, stdout/stderr are redirected to the session
    transcript (``output/logs/{session}/{node}.md``) and ``SAMDESK_*`` env vars
    identify the instance. Calling this from a BE ``__main__`` makes structured
    logs land in that file, with every secret value it can read redacted.

    ``httpx`` and ``httpcore`` are held at WARNING. cursor-sdk logs every
    request at INFO, and a live run polls often enough that those lines
    would be most of the transcript. Their warnings and errors still pass.
    ``LOG_LEVEL`` does not lower them.

    Returns a logger named after ``SAMDESK_NODE`` or ``name``.
    """
    node = (name or os.environ.get(ENV_NODE) or "samdesk_contracts.node").strip() or "samdesk_contracts.node"
    unique_id = (os.environ.get(ENV_UNIQUE_ID) or "").strip()
    log_path = (os.environ.get(ENV_LOG_PATH) or "").strip()

    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(
            level=os.environ.get("LOG_LEVEL", "INFO"),
            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        )
    # cursor-sdk's bridge logs ``HTTP Request: POST …`` at INFO on these
    # names. One ListRuns poll is about every 11 seconds per live run, so
    # the request lines bury status, launch, and handoff. Held at WARNING
    # even when LOG_LEVEL is DEBUG: a request is not a session event.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    redact_log_handlers(root)

    logger = logging.getLogger(node)
    if unique_id or log_path:
        logger.debug(
            "node logging configured unique_id=%s log_path=%s",
            unique_id or "(none)",
            log_path or "(none)",
        )
    return logger


def _fe_node_name(node: str) -> str:
    return (node or "fe").strip() or "fe"


def _fe_error_key(node: str, instance: str | None) -> tuple[str, str]:
    """Dedupe key: type label, then the hosted tag.

    An empty instance keeps the old single-key behavior for a caller that
    has no tag (frame-pump names already include the owner id).
    """
    name = _fe_node_name(node)
    ident = (instance or "").strip()
    return (name, ident)


def log_fe_error(
    node: str,
    message: str,
    exc: BaseException | None = None,
    *,
    instance: str | None = None,
) -> None:
    """Append an FE failure to the canvas log.

    FE nodes run inside the canvas process. The canvas attaches a file
    handler to the root logger (``output/logs/{session}/canvas.md``), so this
    record lands there. The line is ``{node}: {message}``. The same instance
    and message is written once until ``clear_fe_error`` for that instance,
    or a different message. ``instance`` is the hosted tag (the canvas
    ``tag_prefix``). Two nodes of one type each pass their own tag, so a
    healthy poll cannot re-arm the other.
    """
    name, ident = _fe_error_key(node, instance)
    text = " ".join(str(message or "").split())
    if not text and exc is not None:
        text = str(exc) or type(exc).__name__
    if not text:
        return
    with _fe_error_lock:
        if _last_fe_error.get((name, ident)) == text:
            return
        _last_fe_error[(name, ident)] = text
    logger = logging.getLogger("samdesk.canvas")
    if exc is not None:
        logger.error("%s: %s", name, text, exc_info=exc)
    else:
        logger.error("%s: %s", name, text)


def last_fe_error(instance: str) -> str:
    """The failure an FE instance last logged and has not cleared, or ``""``.

    ``instance`` is the hosted tag passed to ``log_fe_error``. A host reads
    this to tell which node on the graph is in an error state.
    """
    ident = (instance or "").strip()
    if not ident:
        return ""
    with _fe_error_lock:
        for (_name, key), text in _last_fe_error.items():
            if key == ident:
                return text
    return ""


def clear_fe_error(node: str, *, instance: str | None = None) -> None:
    """Allow the next identical ``log_fe_error`` for this instance to be written.

    ``instance`` is the same hosted tag passed to ``log_fe_error``. Clearing
    one node does not re-arm another node of the same type.
    """
    key = _fe_error_key(node, instance)
    with _fe_error_lock:
        _last_fe_error.pop(key, None)
