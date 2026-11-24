<API>

LIST_TICKETS(tag_prefix) → [{id, title, url, failed, reason}, ...]
Tickets on the board. Call this to get ids; pass id to SEND_TICKETS.
`failed` is `1` when the newest order errored, and `reason` is the short cause.
Empty when that tag is not hosted.

SEND_TICKETS(tag_prefix, ticket_id) → bool
Act on one id from LIST_TICKETS. Same path as the row button, in the live
output mode. WORK_ORDER publishes a work hash (the issue is the instructions,
and the cabled TARGET is `ref`). A missing TARGET, or a blank one, leaves
the ref empty; the factory chooses the base branch. The row drops. The next
poll shows it again when that order is still on the node it was handed to.
COMMAND broadcasts the title and body. TARGET broadcasts `#<number>`. Those two
leave the row and do not claim it.
After that output is sent, the WHEN output fires once. A press that does not
send — a missing REPO, an unknown id, or a dispatch that does not land —
does not fire WHEN.
False when the id is absent, a required input is missing, or the action
does not land.

CHANGE_TARGET_LABEL(tag_prefix, label) → bool
Point the target-label combo at `label`. A blank label becomes `agent-ready`.
Clears the board. The next POLL_REMOTE fetches that queue; this call does not.
False when that tag is not hosted.

POLL_REMOTE(tag_prefix)
Fetch labeled issues once. Callers own the schedule. A WHEN cable
is the usual caller; an orchestrator may call `poll_remote(tag_prefix)` directly.

</API>
<connections>

Input for REPO
Input for TARGET
Input for WHEN
Output for WHEN
Output for WORK_ORDER
Output for COMMAND
Output for TARGET

</connections>
