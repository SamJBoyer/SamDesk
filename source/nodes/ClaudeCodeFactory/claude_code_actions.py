"""ClaudeCodeFactory: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec

SUMMARY = (
    "Runs the Claude Code CLI on a Claude subscription, in the isolated agent-host container, "
    "for each task it receives and follows it to a pull request."
)

PINS: tuple[PinSpec, ...] = (
    PinSpec("task", "task", "in", required=True, description="Work orders arrive here from Work Stage or a switch."),
    PinSpec(
        "model",
        "model",
        "in",
        required=False,
        description="An anthropic:<id> model. A model from another provider is refused with a fault on the node.",
    ),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="LIST_QUEUED_ORDERS",
        fn="claude_code_frontend.app.list_queued_orders",
        summary="Orders waiting for a Claude Code run (a free slot, or a launch waiting out a retry).",
        returns="[{order_id, title, status, pr_url, issue}]",
        read_only=True,
    ),
    NodeAction(
        name="LIST_RUNNING_CLOUD_AGENTS",
        fn="claude_code_frontend.app.list_running_cloud_agents",
        summary="Claude Code runs that are running now.",
        returns="[{agent_id, order_id, title, status}]",
        read_only=True,
    ),
    NodeAction(
        name="ABORT_CLOUD_AGENT",
        fn="claude_code_frontend.app.abort_cloud_agent",
        summary="Abort a running Claude Code run: every process of its slot is killed and the order is recorded as failed.",
        params=(
            ActionParam("agent_id", "str", "An agent_id (a run key, cc-<order_id>) from LIST_RUNNING_CLOUD_AGENTS."),
        ),
        returns="bool",
        destructive=True,
        external=True,
    ),
    NodeAction(
        name="REMOVE_QUEUED_ORDER",
        fn="claude_code_frontend.app.remove_queued_order",
        summary="Refuse a queued order before it launches; it is recorded as cancelled.",
        params=(
            ActionParam("order_id", "str", "An order_id from LIST_QUEUED_ORDERS."),
        ),
        returns="bool",
        destructive=True,
        external=True,
    ),
    NodeAction(
        name="LIST_COMPLETED_ORDERS",
        fn="claude_code_frontend.app.list_completed_orders",
        summary="Orders that finished, failed, or were cancelled, with why a failed one failed.",
        returns="[{order_id, title, status, pr_url, issue, reason}]",
        read_only=True,
    ),
    NodeAction(
        name="DISMISS_COMPLETED_ORDER",
        fn="claude_code_frontend.app.dismiss_completed_order",
        summary="Take one completed order off the column. The run and its record are left as they are.",
        params=(
            ActionParam("order_id", "str", "An order_id from LIST_COMPLETED_ORDERS."),
        ),
        returns="bool",
        destructive=True,
    ),
)
