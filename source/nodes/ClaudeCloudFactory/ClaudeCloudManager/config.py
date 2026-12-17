"""What ``setup`` asks Anthropic for, and what a launch reads back.

Everything here is plain data so tests can assert on it without a client.
Every shape was checked against ``anthropic==2.22.0`` (``client.beta.agents``,
``.environments``, ``.sessions``, ``.vaults``); see the README for the list.
"""

from __future__ import annotations

from typing import Any, Mapping

from samdesk_contracts.wire import claude_cloud as wire
from samdesk_contracts.wire.factory import DEFAULT_ANTHROPIC_MODEL

AGENT_NAME = "SamDesk coding agent"
ENVIRONMENT_NAME = "SamDesk cloud"
VAULT_NAME = "SamDesk GitHub"
CREDENTIAL_NAME = "SamDesk GitHub MCP"
# Tags Setup puts on what it creates, so a lost ``CLAUDECLOUD:CONFIG`` can adopt the
# existing agent / environment by name instead of creating a second one.
MANAGED_BY = "samdesk"

GITHUB_MCP_NAME = "github"
GITHUB_MCP_URL = "https://api.githubcopilot.com/mcp/"
# The agent may open and read pull requests. It may not merge, delete or
# change anything else on GitHub: the toolset is an allowlist.
GITHUB_MCP_TOOLS = (
    "create_pull_request",
    "list_pull_requests",
    "get_pull_request",
    "update_pull_request",
)

# Under ``limited`` networking: the host that serves the repository, plus the
# package registries and the MCP endpoint through the two ``allow_*`` flags.
ENVIRONMENT_HOSTS = ("github.com", "api.github.com")

SYSTEM_PROMPT = """\
You are an unattended coding agent. A work order arrives as one message; the \
repository it names is already cloned in your sandbox under /workspace.

Rules:
- Do exactly what the order asks and nothing else. Keep the change small and \
self-contained, do not reformat unrelated code, and do not add dependencies \
unless the order requires one.
- You cannot ask a person anything. If the order is unclear, make the most \
conservative reasonable choice and say what you chose in the pull request.
- Run the project's tests or checks that apply to your change before you push.
- Use git for version control. `git push` works against the repository you were \
given; no credential is needed or available in the sandbox.
- Open pull requests with the GitHub tools (`create_pull_request`), never with \
a command line client. You may read pull requests; do not try to merge, close \
or delete anything.
- When the order's steps are done, stop. Do not wait for review and do not \
start new work.
"""


def agent_tools() -> list[dict[str, Any]]:
    """Toolset: every built-in tool allowed without confirmation, web off, GitHub PR tools only.

    ``always_allow`` on both toolsets, so a session never sits idle with
    ``requires_action``. (An ``mcp_toolset`` defaults to ``always_ask``.)
    """
    allow = {"type": "always_allow"}
    return [
        {
            "type": "agent_toolset_20260401",
            "default_config": {"enabled": True, "permission_policy": allow},
            "configs": [
                {"name": "web_fetch", "enabled": False},
                {"name": "web_search", "enabled": False},
            ],
        },
        {
            "type": "mcp_toolset",
            "mcp_server_name": GITHUB_MCP_NAME,
            "default_config": {"enabled": False, "permission_policy": allow},
            "configs": [
                {"name": tool, "enabled": True, "permission_policy": allow}
                for tool in GITHUB_MCP_TOOLS
            ],
        },
    ]


def agent_mcp_servers() -> list[dict[str, str]]:
    return [{"type": "url", "name": GITHUB_MCP_NAME, "url": GITHUB_MCP_URL}]


def agent_params(model: str = DEFAULT_ANTHROPIC_MODEL) -> dict[str, Any]:
    """Keyword arguments shared by ``agents.create`` and ``agents.update``."""
    return {
        "model": model,
        "system": SYSTEM_PROMPT,
        "description": "SamDesk ClaudeCloudFactory: unattended coding agent that opens pull requests.",
        "mcp_servers": agent_mcp_servers(),
        "tools": agent_tools(),
        "metadata": {"managed_by": MANAGED_BY},
    }


def environment_config() -> dict[str, Any]:
    """``cloud`` environment, ``limited`` networking."""
    return {
        "type": "cloud",
        "networking": {
            "type": "limited",
            "allow_package_managers": True,
            "allow_mcp_servers": True,
            "allowed_hosts": list(ENVIRONMENT_HOSTS),
        },
    }


def stored_config(raw: Mapping[str, Any] | None) -> dict[str, str]:
    return wire.parse_claudecloud_config(raw)
