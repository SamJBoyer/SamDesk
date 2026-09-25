<API>

LIST_QUEUED_ORDERS(tag_prefix) → [{order_id, title, status}, ...]
Orders waiting for a cloud agent. Call this to get ids; pass order_id to REMOVE_QUEUED_ORDER.

LIST_RUNNING_CLOUD_AGENTS(tag_prefix) → [{agent_id, order_id, title, status}, ...]
Agents that currently have a Cursor VM. Call this to get ids; pass agent_id to ABORT_CLOUD_AGENT.

ABORT_CLOUD_AGENT(tag_prefix, agent_id) → bool
Cancel a running agent from LIST_RUNNING_CLOUD_AGENTS. Writes CLOUDFINISHED cancelled; the BE stops the VM.

REMOVE_QUEUED_ORDER(tag_prefix, order_id) → bool
Refuse a queued order from LIST_QUEUED_ORDERS before it launches. Writes CLOUDFINISHED cancelled with no agent_id.

</API>
<connections>

Sink for WORK

</connections>
