"""Cursor Remote Factory board."""

from cloud_remote_frontend.app import (
    abort_cloud_agent,
    dismiss_completed_order,
    get_completed_order_status,
    list_available_remote,
    list_completed_orders,
    list_queued_orders,
    list_running_cloud_agents,
    remove_queued_order,
    select_available_remote,
)

__all__ = [
    "abort_cloud_agent",
    "dismiss_completed_order",
    "get_completed_order_status",
    "list_available_remote",
    "list_completed_orders",
    "list_queued_orders",
    "list_running_cloud_agents",
    "remove_queued_order",
    "select_available_remote",
]
