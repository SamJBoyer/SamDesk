<API>

LIST_QUEUED_ORDERS(tag_prefix) → [{order_id, title, status, pr_url, issue}, ...]
Orders waiting for a Claude session. Call this to get ids; pass order_id to REMOVE_QUEUED_ORDER. Rows have the same shape as the completed list; pr_url is "" here.

LIST_RUNNING_CLOUD_AGENTS(tag_prefix) → [{agent_id, order_id, title, status}, ...]
Claude sessions that are running now. agent_id is the Managed Agents session id (sesn_...). Call this to get ids; pass agent_id to ABORT_CLOUD_AGENT. A session that opened its pull request stays here, with status "PR open · stopping agent", until it is confirmed stopped; only then does the order move to the completed list as finished.

ABORT_CLOUD_AGENT(tag_prefix, agent_id) → bool
Abort a running session from LIST_RUNNING_CLOUD_AGENTS. Writes CLOUDFINISHED error so the order stays on the completed column as failed. The BE interrupts the session. External and destructive: it stops paid work that cannot be resumed from the board.

REMOVE_QUEUED_ORDER(tag_prefix, order_id) → bool
Refuse a queued order from LIST_QUEUED_ORDERS before it launches. Writes CLOUDFINISHED cancelled with no agent_id. External and destructive.

LIST_COMPLETED_ORDERS(tag_prefix) → [{order_id, title, status, pr_url, issue, reason}, ...]
Orders that finished, failed, or were cancelled. Call this to get ids; pass order_id to DISMISS_COMPLETED_ORDER. pr_url is the pull request the session opened ("" when there is none, e.g. an error or a cancel). issue is the issue number the order carries from its WORK package, "" when it has none. reason says why a failed order failed when the back-end knows ("budget reached" when the session hit BUDGET_USD; "" otherwise, always "" for a finished or cancelled order). A session that hit its budget is a failed order (status "error") with reason "budget reached".

DISMISS_COMPLETED_ORDER(tag_prefix, order_id) → bool
Remove one completed order from the column. The ticket leaves the board only. Nothing is written to CLOUDFINISHED and the run is left as it is. A new front-end instance shows the order again, because the settlement record stays.

</API>
<connections>

Input for TASK
Input for MODEL (optional)

TASK carries the work order from Task Stage or a switch. MODEL is checked, not used to launch: a value that is not `anthropic:<id>` (a Cursor id, `cursor:<id>`) turns the node's lamp red and its MODEL label red, with the refusal in the tooltip and the canvas log. The model each order carries (Task Stage) is what the session runs; an order whose model is from another provider fails at launch as a startup error.

Parameters

BUDGET_USD: hard dollar cap per session at list price; empty means no cap. A value that is not a positive number is a startup error for each order, never "no cap".
MAX_DEPTH: rows each well reserves; extra orders scroll.

</connections>
