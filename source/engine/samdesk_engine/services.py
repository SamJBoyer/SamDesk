"""Process services the engine starts before any panel exists.

``begin_session`` opens this Engine's log session (a new
``output/logs/{session}/`` folder that ``CURRENT`` points at) and files its log
records there: ``samdesk.supervisor`` records go to ``supervisor.md``, every
other record to ``canvas.md``. ``start_supervisor`` starts the in-process
Supervisor (``samdesk_engine.supervisor``).
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Optional

from samdesk_contracts import dev_flush_mode_enabled, flush_live_redis
from samdesk_contracts.log_session import begin_log_session, session_log_path
from samdesk_contracts.secrets import RedactingFormatter

from samdesk_engine.supervisor import Supervisor

if TYPE_CHECKING:
    from samdesk_engine.engine import Engine
    from samdesk_engine.mcp import McpService

log = logging.getLogger("samdesk.engine")

LOG_ENDPOINT = "canvas"
SUPERVISOR_ENDPOINT = "supervisor"
SUPERVISOR_LOGGER = "samdesk.supervisor"
_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


class _NotSupervisor(logging.Filter):
    """Keep Supervisor records out of ``canvas.md``; they have their own file."""

    def filter(self, record: logging.LogRecord) -> bool:
        name = record.name
        return not (name == SUPERVISOR_LOGGER or name.startswith(SUPERVISOR_LOGGER + "."))


def _file_handler(endpoint: str) -> logging.Handler:
    handler = logging.FileHandler(
        session_log_path(endpoint), encoding="utf-8", errors="replace"
    )
    handler.setFormatter(RedactingFormatter(_FORMAT))
    return handler


def begin_session() -> list[tuple[logging.Logger, logging.Handler]]:
    """Start this Engine's log session and attach ``canvas.md`` and
    ``supervisor.md``. Returns ``(logger, handler)`` pairs for ``end_session``.

    A failure is logged and leaves the console logging as it was.
    """
    attached: list[tuple[logging.Logger, logging.Handler]] = []
    try:
        session = begin_log_session(supervisor_pid=os.getpid())
        canvas = _file_handler(LOG_ENDPOINT)
        canvas.addFilter(_NotSupervisor())
        root = logging.getLogger()
        root.addHandler(canvas)
        attached.append((root, canvas))
        supervisor_log = logging.getLogger(SUPERVISOR_LOGGER)
        supervisor = _file_handler(SUPERVISOR_ENDPOINT)
        supervisor_log.addHandler(supervisor)
        if supervisor_log.level == logging.NOTSET:
            # Launch / kill / reap lines are the point of supervisor.md.
            supervisor_log.setLevel(logging.INFO)
        attached.append((supervisor_log, supervisor))
        log.info("Session log %s", session)
    except Exception:
        log.exception("Could not open the log session")
    return attached


def end_session(attached: list[tuple[logging.Logger, logging.Handler]]) -> None:
    """Detach and close what ``begin_session`` attached."""
    for logger, handler in attached:
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass


def start_supervisor() -> Supervisor:
    """Flush Redis when DEV_FLUSH_MODE is on, then start the Supervisor.

    Quick: no child process to wait for. Panels build after this, so a graph's
    BE LAUNCHREQUESTs find ``SUPERVISOR:ALIVE``. The flush comes first so the
    Supervisor creates its consumer groups and keys on an empty database.
    Neither failure stops the UI.
    """
    if dev_flush_mode_enabled():
        log.warning("DEV_FLUSH_MODE: flushing Redis")
        try:
            flush_live_redis()
        except Exception:
            log.exception("DEV_FLUSH_MODE: Redis flush failed")
    supervisor = Supervisor()
    supervisor.start()
    return supervisor


def start_mcp(engine: "Engine", port: Optional[int] = None) -> Optional["McpService"]:
    """Start the MCP server for ``engine``, or None when it is off or cannot bind.

    ``SAMDESK_MCP=0`` disables it. A taken port (a second Engine on this
    machine) is one log line; the UI runs without MCP. Never raises.
    """
    try:
        from samdesk_engine.mcp import McpService, mcp_enabled

        if not mcp_enabled():
            log.info("MCP server disabled (SAMDESK_MCP=0)")
            return None
        service = McpService(engine, port=port)
        return service if service.start() else None
    except Exception:
        log.exception("MCP server failed to start; continuing without it")
        return None
