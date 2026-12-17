"""SamDesk MCP server: an Engine subsystem that lets an agent build, run, and
explain SamDesk graphs.

Started by ``Engine.start_services()`` and stopped by ``Engine.stop_services()``,
like the Supervisor. It runs on its own thread with its own asyncio loop and
reaches Dear PyGui, the graph model, and the board only through
``Engine.call_on_frame``. See ``README.md`` in this folder.

``McpService`` loads on first use, so importing this package does not import
the MCP SDK.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from samdesk_engine.mcp.settings import (
    DEFAULT_PORT,
    ENV_BIND,
    ENV_ENABLED,
    ENV_PORT,
    ENV_READONLY,
    MCP_PATH,
    mcp_enabled,
    mcp_port,
    read_only,
)

if TYPE_CHECKING:
    from samdesk_engine.mcp.service import McpService

__all__ = [
    "DEFAULT_PORT",
    "ENV_BIND",
    "ENV_ENABLED",
    "ENV_PORT",
    "ENV_READONLY",
    "MCP_PATH",
    "McpService",
    "mcp_enabled",
    "mcp_port",
    "read_only",
]


def __getattr__(name: str) -> Any:
    if name == "McpService":
        from samdesk_engine.mcp.service import McpService

        return McpService
    raise AttributeError(f"module 'samdesk_engine.mcp' has no attribute {name!r}")
