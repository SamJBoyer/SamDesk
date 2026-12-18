<API>

LIST_QUEUED_ORDERS(tag_prefix) → [{order_id, title, status, pr_url, issue}, ...]
Orders waiting for a Claude Code run: no slot is free (MAX_AGENTS runs are live), or a launch is waiting out a retry. Call this to get ids; pass order_id to REMOVE_QUEUED_ORDER. Rows have the same shape as the completed list; pr_url is "" here.

LIST_RUNNING_CLOUD_AGENTS(tag_prefix) → [{agent_id, order_id, title, status}, ...]
Claude Code runs that are running now, including a run still waiting for a slot on agent-host. agent_id is the run key (cc-<order_id>). Call this to get ids; pass agent_id to ABORT_CLOUD_AGENT. A run that opened its pull request stays here until it is confirmed stopped; only then does the order move to the completed list as finished. While a fix is still pushing, the run shows as running.

ABORT_CLOUD_AGENT(tag_prefix, agent_id) → bool
Abort a running run from LIST_RUNNING_CLOUD_AGENTS. Writes CLOUDFINISHED error so the order stays on the completed column as failed. The BE asks agent-host to kill every process of the run's slot and settles only once agent-host confirms. External and destructive: it stops work that cannot be resumed from the board.

REMOVE_QUEUED_ORDER(tag_prefix, order_id) → bool
Refuse a queued order from LIST_QUEUED_ORDERS before it launches. Writes CLOUDFINISHED cancelled with no agent_id. External and destructive.

LIST_COMPLETED_ORDERS(tag_prefix) → [{order_id, title, status, pr_url, issue, reason}, ...]
Orders that finished, failed, or were cancelled. Call this to get ids; pass order_id to DISMISS_COMPLETED_ORDER. pr_url is the pull request the agent opened ("" when there is none, e.g. an error or a cancel). issue is the issue number the order carries from its WORK package, "" when it has none. reason says why a failed order failed, as the BE recorded it ("" for a finished or cancelled order, or when none was recorded): "Claude usage limit: ..." when the subscription's limit was reached, "agent-host is not running (...)" when the runner had no fresh heartbeat, "AGENT_GH_TOKEN is not set ..." when agent-host has no token for the agent, "timed out after N min", "stopped at the turn limit (MAX_TURNS n)", "no pull request and nothing pushed to <branch>". Text the agent itself wrote is marked [agent output: '...'].

DISMISS_COMPLETED_ORDER(tag_prefix, order_id) → bool
Remove one completed order from the column. The ticket leaves the board only. Nothing is written to CLOUDFINISHED and the run is left as it is. A new front-end instance shows the order again, because the settlement record stays.

</API>
<connections>

Input for TASK
Input for MODEL (optional)

TASK carries the work order from Work Stage or a switch. MODEL is checked, not used to launch: a value that is not `anthropic:<id>` (a Cursor id, `cursor:<id>`) turns the node's lamp red and its MODEL label red, with the refusal in the tooltip and the canvas log. The model each order carries (Work Stage) is what the run uses; an order whose model is from another provider fails at launch as a startup error.

Parameters

MAX_AGENTS: live Claude Code runs at once for this member, 1 to 4 (agent-host has four slots). Default 1. The rest of the orders wait in order. Set it on the agents field or with set_parameters; read when the back-end starts.
RUN_TIMEOUT_MIN: minutes before agent-host stops a run and the order fails. Default 60.
MAX_TURNS: passed to the CLI as --max-turns. Default 200.
MAX_DEPTH: rows each well reserves; extra orders scroll.

The node's lamp is also red when agent-host has no fresh heartbeat or has not installed its egress filter (the tooltip says which), before an order has to fail.

</connections>
