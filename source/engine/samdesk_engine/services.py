"""Process services the engine starts before any panel exists."""

from __future__ import annotations

import logging

from samdesk_contracts import (
    dev_flush_mode_enabled,
    ensure_supervisor_running,
    flush_live_redis,
)
from samdesk_contracts.log_session import attach_log_session, session_log_path
from samdesk_contracts.secrets import RedactingFormatter

log = logging.getLogger("samdesk.engine")

LOG_ENDPOINT = "canvas"


def start_supervisor() -> bool:
    """Flush Redis when DEV_FLUSH_MODE is on, then make sure Supervisor is alive.

    Panels build after this, so a graph's BE LAUNCHREQUESTs find a Supervisor.
    The flush comes first so the new Supervisor recreates consumer groups and
    SUPERVISOR:ALIVE / SINGLETON on an empty database. Neither failure stops
    the UI.
    """
    if dev_flush_mode_enabled():
        log.warning("DEV_FLUSH_MODE: flushing Redis")
        try:
            flush_live_redis()
        except Exception:
            log.exception("DEV_FLUSH_MODE: Redis flush failed")
    ok = ensure_supervisor_running()
    if not ok:
        log.error("Supervisor BE failed to start (see output/logs/CURRENT → supervisor.md)")
    attach_session_log()
    return ok


def attach_session_log() -> None:
    """Append this process's log records to the Supervisor session's canvas.md."""
    try:
        attach_log_session()
        path = session_log_path(LOG_ENDPOINT)
        handler = logging.FileHandler(path, encoding="utf-8", errors="replace")
        handler.setFormatter(
            RedactingFormatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        logging.getLogger().addHandler(handler)
        log.info("Session log %s", path)
    except Exception:
        log.exception("Could not attach %s.md", LOG_ENDPOINT)
