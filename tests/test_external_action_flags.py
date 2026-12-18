"""Every action that can start, abort or merge agent work is flagged ``external``.

Headless. The MCP instructions tell an orchestrator to warn the user before an
action marked ``external``. A dispatching action left unflagged ships silently,
so this lists the known dispatchers and fails on a new action that nobody has
classified.
"""

from __future__ import annotations

import pytest

from samdesk_contracts import discover_frontends

# (node, action) pairs that can start, abort or redirect a factory launch.
EXTERNAL = {
    ("BranchSelector", "SEND_TICKETS"),
    ("IssueSelector", "SEND_TICKETS"),
    ("MergeResolver", "SEND_TICKET"),
    ("TaskStage", "STAMP"),
    ("Pulse", "PULSE"),
    ("IssueBuilder", "FILE_ISSUE"),
    ("CursorCloudFactory", "ABORT_CLOUD_AGENT"),
    ("CursorRemoteFactory", "abort_cloud_agent"),
    ("CursorRemoteFactory", "select_available_remote"),
    # A Claude Code run spends the owner's subscription and runs an agent with a shell
    # on agent-host: an abort kills one, and a remove refuses an order that would
    # have launched one (#557).
    ("ClaudeCodeFactory", "ABORT_CLOUD_AGENT"),
    ("ClaudeCodeFactory", "REMOVE_QUEUED_ORDER"),
}

# Actions that are reviewed and deliberately not external (read-only, local
# state, or a cancel of a queued order that never launched). A new action must
# be added here or to EXTERNAL.
INTERNAL = {
    ("BranchSelector", "SET_PR_BOX"), ("BranchSelector", "SET_GREEN_BOX"),
    ("BranchSelector", "SET_RED_BOX"), ("BranchSelector", "LIST_TICKETS"),
    ("BranchSelector", "HIGHLIGHT_TICKET"), ("BranchSelector", "POLL_REMOTE"),
    ("CursorCloudFactory", "LIST_QUEUED_ORDERS"), ("CursorCloudFactory", "LIST_RUNNING_CLOUD_AGENTS"),
    ("CursorCloudFactory", "REMOVE_QUEUED_ORDER"), ("CursorCloudFactory", "LIST_COMPLETED_ORDERS"),
    ("CursorCloudFactory", "DISMISS_COMPLETED_ORDER"),
    ("ClaudeCodeFactory", "LIST_QUEUED_ORDERS"), ("ClaudeCodeFactory", "LIST_RUNNING_CLOUD_AGENTS"),
    ("ClaudeCodeFactory", "LIST_COMPLETED_ORDERS"), ("ClaudeCodeFactory", "DISMISS_COMPLETED_ORDER"),
    ("CursorRemoteFactory", "list_queued_orders"), ("CursorRemoteFactory", "remove_queued_order"),
    ("CursorRemoteFactory", "list_running_cloud_agents"), ("CursorRemoteFactory", "list_completed_orders"),
    ("CursorRemoteFactory", "get_completed_order_status"), ("CursorRemoteFactory", "dismiss_completed_order"),
    ("CursorRemoteFactory", "list_available_remote"),
    ("IssueSelector", "LIST_TICKETS"), ("IssueSelector", "CHANGE_TARGET_LABEL"),
    ("IssueSelector", "POLL_REMOTE"),
    ("MergeResolver", "LIST_TICKETS"), ("MergeResolver", "POLL_REMOTE"),
}


@pytest.fixture(scope="module")
def actions() -> dict[tuple[str, str], object]:
    return {
        (node, a.name): a
        for node, spec in discover_frontends().items()
        for a in (spec.actions or ())
    }


@pytest.mark.parametrize("key", sorted(EXTERNAL))
def test_dispatching_action_is_external(actions, key) -> None:
    assert key in actions, f"{key} is gone; update EXTERNAL"
    assert actions[key].external, f"{key} can start agent work and must be external=True"


def test_every_other_action_with_a_dispatch_word_is_classified(actions) -> None:
    unflagged = {k for k, a in actions.items() if not a.external}
    words = ("SEND", "STAMP", "PULSE", "LAUNCH", "ABORT", "MERGE", "FILE", "SELECT_AVAILABLE")
    risky = {k for k in unflagged if any(w in k[1].upper() for w in words)}
    assert not risky, f"unflagged actions that look like dispatch: {sorted(risky)}"


def test_new_actions_must_be_classified(actions) -> None:
    unknown = {k for k in actions if k not in EXTERNAL and k not in INTERNAL}
    # Local-state actions of other nodes are fine; only factory/selector/stage
    # nodes must be listed so a new dispatcher is noticed.
    watched = {
        "BranchSelector", "IssueSelector", "MergeResolver", "TaskStage", "Pulse",
        "IssueBuilder", "CursorCloudFactory", "CursorRemoteFactory", "ClaudeCodeFactory",
        "WorkOrderStage",
    }
    unknown = {k for k in unknown if k[0] in watched}
    assert not unknown, f"classify these in EXTERNAL or INTERNAL: {sorted(unknown)}"
