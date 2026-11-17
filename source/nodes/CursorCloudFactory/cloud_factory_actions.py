"""CursorCloudFactory: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec

SUMMARY = "Launches a Cursor cloud agent for each work order it receives and follows it to a pull request."

PINS: tuple[PinSpec, ...] = (
    PinSpec("where", "where", "in", required=True, description="Work orders arrive here from a work stage or a switch."),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="LIST_QUEUED_ORDERS",
        fn="cloud_factory_frontend.app.list_queued_orders",
        summary="Orders waiting for a cloud agent.",
        returns="[{order_id, title, status}]",
        read_only=True,
    ),
    NodeAction(
        name="LIST_RUNNING_CLOUD_AGENTS",
        fn="cloud_factory_frontend.app.list_running_cloud_agents",
        summary="Agents that currently have a Cursor VM.",
        returns="[{agent_id, order_id, title, status}]",
        read_only=True,
    ),
    NodeAction(
        name="ABORT_CLOUD_AGENT",
        fn="cloud_factory_frontend.app.abort_cloud_agent",
        summary="Abort a running cloud agent: its Cursor VM is stopped and the order is recorded as failed.",
        params=(
            ActionParam("agent_id", "str", "An agent_id from LIST_RUNNING_CLOUD_AGENTS."),
        ),
        returns="bool",
        destructive=True,
        external=True,
    ),
    NodeAction(
        name="REMOVE_QUEUED_ORDER",
        fn="cloud_factory_frontend.app.remove_queued_order",
        summary="Refuse a queued order before it launches; it is recorded as cancelled.",
        params=(
            ActionParam("order_id", "str", "An order_id from LIST_QUEUED_ORDERS."),
        ),
        returns="bool",
        destructive=True,
    ),
    NodeAction(
        name="LIST_COMPLETED_ORDERS",
        fn="cloud_factory_frontend.app.list_completed_orders",
        summary="Orders that finished, failed, or were cancelled.",
        returns="[{order_id, title, status}]",
        read_only=True,
    ),
    NodeAction(
        name="DISMISS_COMPLETED_ORDER",
        fn="cloud_factory_frontend.app.dismiss_completed_order",
        summary="Take one completed order off the column. The run and its record are left as they are.",
        params=(
            ActionParam("order_id", "str", "An order_id from LIST_COMPLETED_ORDERS."),
        ),
        returns="bool",
        destructive=True,
    ),
)
