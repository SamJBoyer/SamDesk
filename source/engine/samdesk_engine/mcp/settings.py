"""Environment switches for the MCP server. No MCP SDK import here."""

from __future__ import annotations

import os
from typing import Mapping, Optional

ENV_ENABLED = "SAMDESK_MCP"
ENV_PORT = "SAMDESK_MCP_PORT"
ENV_BIND = "SAMDESK_MCP_BIND"
ENV_READONLY = "SAMDESK_MCP_READONLY"

DEFAULT_PORT = 8765
DEFAULT_BIND = "127.0.0.1"
MCP_PATH = "/mcp"

_OFF = frozenset({"0", "false", "no", "off"})
_ON = frozenset({"1", "true", "yes", "on"})

# The only names a request may address this server by, and the only browser
# origins it answers. Anything else is a DNS-rebinding attempt or a remote
# caller; remote access is not part of this server.
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")


def _env(env: Optional[Mapping[str, str]]) -> Mapping[str, str]:
    return os.environ if env is None else env


def mcp_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """False only when ``SAMDESK_MCP`` is ``0`` / ``false`` / ``no`` / ``off``."""
    return (_env(env).get(ENV_ENABLED) or "").strip().lower() not in _OFF


def mcp_port(env: Optional[Mapping[str, str]] = None) -> int:
    """``SAMDESK_MCP_PORT``, or 8765 when unset or not a port number."""
    raw = (_env(env).get(ENV_PORT) or "").strip()
    try:
        port = int(raw)
    except ValueError:
        return DEFAULT_PORT
    return port if 0 <= port <= 65535 else DEFAULT_PORT


def bind_host(env: Optional[Mapping[str, str]] = None) -> str:
    """Interface to listen on. Loopback, unless the container sets ``0.0.0.0``
    so Docker's loopback-only publish can reach it."""
    return (_env(env).get(ENV_BIND) or "").strip() or DEFAULT_BIND


def read_only(env: Optional[Mapping[str, str]] = None) -> bool:
    """True when ``SAMDESK_MCP_READONLY`` is on: every mutating tool is refused."""
    return (_env(env).get(ENV_READONLY) or "").strip().lower() in _ON


def allowed_hosts() -> list[str]:
    """``Host`` header values this server answers (any port on a loopback name)."""
    hosts: list[str] = []
    for name in LOOPBACK_HOSTS:
        hosts.extend([name, f"{name}:*"])
    return hosts


def allowed_origins() -> list[str]:
    """Browser ``Origin`` values this server answers: loopback only."""
    origins: list[str] = []
    for name in LOOPBACK_HOSTS:
        for scheme in ("http", "https"):
            origins.extend([f"{scheme}://{name}", f"{scheme}://{name}:*"])
    return origins
