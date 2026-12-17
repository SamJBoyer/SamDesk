<API>

list_queued_orders(tag_prefix) -> list:order_id
Orders waiting for a cloud agent. Call this to get ids; pass order_id to remove_queued_order.

remove_queued_order(tag_prefix, order_id) -> bool
Refuse a queued order from list_queued_orders before it launches. Writes CLOUDFINISHED cancelled with no agent_id.

list_running_cloud_agents(tag_prefix) -> list:order_id
Orders that currently have an agent on the selected remote. Call this to get ids; pass order_id to abort_cloud_agent.

abort_cloud_agent(tag_prefix, order_id) -> bool
Abort a running agent from list_running_cloud_agents. Writes CLOUDFINISHED error so the order stays on the completed column as failed. The BE stops the agent.

list_completed_orders(tag_prefix) -> list:{order_id, title, status, pr_url, issue}
Orders that finished, failed, or were cancelled. Call this to get ids; pass order_id to get_completed_order_status or dismiss_completed_order. pr_url is the pull request the agent opened ("" when there is none). issue is the issue number the order carries from its WORK package, "" when it has none. Unlike the other two lists, which are order ids, this one returns rows (#461).

get_completed_order_status(tag_prefix, order_id) -> status
Status of one completed order from list_completed_orders. finished, error, startup_error, or cancelled. Empty when that id is not on the column.

dismiss_completed_order(tag_prefix, order_id) -> bool
Remove one completed order from the column. The ticket leaves the board only. Nothing is written to CLOUDFINISHED and the run is left as it is. A new front-end instance shows the order again, because the settlement record stays.

list_available_remote(tag_prefix) -> list:remote_id
Remotes the dropdown can target. remote_id is the machine name shown in the dropdown. Call this to get ids; pass remote_id to select_available_remote.

select_available_remote(tag_prefix, remote_id) -> bool
Choose the remote the next launch uses. The id must come from list_available_remote.

</API>
<connections>

Input for TASK

</connections>
