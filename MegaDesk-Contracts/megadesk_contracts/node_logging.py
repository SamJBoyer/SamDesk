"""Shared BE/FE logging setup for MegaDesk nodes."""

from __future__ import annotations

import logging
import os
import threading
from typing import Optional

from megadesk_contracts.node_runtime import ENV_LOG_PATH, ENV_NODE, ENV_UNIQUE_ID
from megadesk_contracts.secrets import redact_log_handlers

# Last FE failure written for each node. A poll that keeps failing the same
# way must not fill canvas.md; a different message, or the same one after
# clear_fe_error, is written again.
_last_fe_error: dict[str, str] = {}
_fe_error_lock = threading.Lock()


def configure_node_logging(name: Optional[str] = None) -> logging.Logger:
    """Configure stderr logging for a node process.

    When launched by Supervisor, stdout/stderr are redirected to the session
    transcript (``Logs/{session}/{node}.md``) and ``MEGADESK_*`` env vars
    identify the instance. Calling this from a BE ``__main__`` makes structured
    logs land in that file, with every secret value it can read redacted.

    Returns a logger named after ``MEGADESK_NODE`` or ``name``.
    """
    node = (name or os.environ.get(ENV_NODE) or "megadesk_contracts.node").strip() or "megadesk_contracts.node"
    unique_id = (os.environ.get(ENV_UNIQUE_ID) or "").strip()
    log_path = (os.environ.get(ENV_LOG_PATH) or "").strip()

    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(
            level=os.environ.get("LOG_LEVEL", "INFO"),
            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        )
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


def log_fe_error(node: str, message: str, exc: BaseException | None = None) -> None:
    """Append an FE failure to the canvas log.

    FE nodes run inside the canvas process. The canvas attaches a file
    handler to the root logger (``Logs/{session}/canvas.md``), so this
    record lands there. The same node and message is written once until
    ``clear_fe_error`` or a different message.
    """
    name = _fe_node_name(node)
    text = " ".join(str(message or "").split())
    if not text and exc is not None:
        text = str(exc) or type(exc).__name__
    if not text:
        return
    with _fe_error_lock:
        if _last_fe_error.get(name) == text:
            return
        _last_fe_error[name] = text
    logger = logging.getLogger("megadesk.canvas")
    if exc is not None:
        logger.error("%s: %s", name, text, exc_info=exc)
    else:
        logger.error("%s: %s", name, text)


def clear_fe_error(node: str) -> None:
    """Allow the next identical ``log_fe_error`` for ``node`` to be written."""
    name = _fe_node_name(node)
    with _fe_error_lock:
        _last_fe_error.pop(name, None)
