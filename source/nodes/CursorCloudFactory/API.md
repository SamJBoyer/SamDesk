<API>

LIST_QUEUED_ORDERS(tag_prefix) → [{order_id, title, status, pr_url, issue}, ...]
Orders waiting for a cloud agent. Call this to get ids; pass order_id to REMOVE_QUEUED_ORDER. Rows have the same shape as the completed list; pr_url is "" here.

LIST_RUNNING_CLOUD_AGENTS(tag_prefix) → [{agent_id, order_id, title, status}, ...]
Agents that currently have a Cursor VM. Call this to get ids; pass agent_id to ABORT_CLOUD_AGENT. An agent that opened its pull request stays here, with status "PR open · stopping agent", until it is confirmed stopped; only then does the order move to the completed list as finished.

ABORT_CLOUD_AGENT(tag_prefix, agent_id) → bool
Abort a running agent from LIST_RUNNING_CLOUD_AGENTS. Writes CLOUDFINISHED error so the order stays on the completed column as failed. The BE stops the VM.

REMOVE_QUEUED_ORDER(tag_prefix, order_id) → bool
Refuse a queued order from LIST_QUEUED_ORDERS before it launches. Writes CLOUDFINISHED cancelled with no agent_id.

LIST_COMPLETED_ORDERS(tag_prefix) → [{order_id, title, status, pr_url, issue}, ...]
Orders that finished, failed, or were cancelled. Call this to get ids; pass order_id to DISMISS_COMPLETED_ORDER. pr_url is the pull request the agent opened ("" when there is none, e.g. an error or a cancel). issue is the issue number the order carries from its WORK package (Issue Selector, Merge Resolver), "" when it has none.

DISMISS_COMPLETED_ORDER(tag_prefix, order_id) → bool
Remove one completed order from the column. The ticket leaves the board only. Nothing is written to CLOUDFINISHED and the run is left as it is. A new front-end instance shows the order again, because the settlement record stays.

</API>
<connections>

Input for TASK

</connections>
