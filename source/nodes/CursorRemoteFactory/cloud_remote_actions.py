"""CursorRemoteFactory: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec

SUMMARY = "Launches a Cursor agent on a chosen self-hosted machine for each task it receives and follows it to a pull request."

PINS: tuple[PinSpec, ...] = (
    PinSpec("task", "task", "in", required=True, description="Tasks arrive here from Task Stage or a switch."),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="list_queued_orders",
        fn="cloud_remote_frontend.app.list_queued_orders",
        summary="Orders waiting for an agent.",
        returns="[order_id]",
        read_only=True,
    ),
    NodeAction(
        name="remove_queued_order",
        fn="cloud_remote_frontend.app.remove_queued_order",
        summary="Refuse a queued order before it launches; it is recorded as cancelled.",
        params=(
            ActionParam("order_id", "str", "An order_id from list_queued_orders."),
        ),
        returns="bool",
        destructive=True,
    ),
    NodeAction(
        name="list_running_cloud_agents",
        fn="cloud_remote_frontend.app.list_running_cloud_agents",
        summary="Orders that currently have an agent on the selected remote.",
        returns="[order_id]",
        read_only=True,
    ),
    NodeAction(
        name="abort_cloud_agent",
        fn="cloud_remote_frontend.app.abort_cloud_agent",
        summary="Abort a running agent: it is stopped on the remote and the order is recorded as failed.",
        params=(
            ActionParam("order_id", "str", "An order_id from list_running_cloud_agents."),
        ),
        returns="bool",
        destructive=True,
        external=True,
    ),
    NodeAction(
        name="list_completed_orders",
        fn="cloud_remote_frontend.app.list_completed_orders",
        summary="Orders that finished, failed, or were cancelled.",
        returns="[{order_id, title, status, pr_url, issue}]",
        read_only=True,
    ),
    NodeAction(
        name="get_completed_order_status",
        fn="cloud_remote_frontend.app.get_completed_order_status",
        summary="Status of one completed order.",
        params=(
            ActionParam("order_id", "str", "An order_id from list_completed_orders."),
        ),
        returns="finished, error, startup_error, or cancelled; empty when the id is not on the column.",
        read_only=True,
    ),
    NodeAction(
        name="dismiss_completed_order",
        fn="cloud_remote_frontend.app.dismiss_completed_order",
        summary="Take one completed order off the column. The run and its record are left as they are.",
        params=(
            ActionParam("order_id", "str", "An order_id from list_completed_orders."),
        ),
        returns="bool",
        destructive=True,
    ),
    NodeAction(
        name="list_available_remote",
        fn="cloud_remote_frontend.app.list_available_remote",
        summary="Machines the dropdown can target.",
        returns="[remote_id]: machine names",
        read_only=True,
    ),
    NodeAction(
        name="select_available_remote",
        fn="cloud_remote_frontend.app.select_available_remote",
        summary="Choose the machine the next launch uses. Queued orders launch on it once it is idle.",
        params=(
            ActionParam("remote_id", "str", "A remote_id from list_available_remote."),
        ),
        returns="bool",
        external=True,
    ),
)
