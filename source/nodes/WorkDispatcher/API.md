<API>

LIST_TICKETS(tag_prefix) → [{id, title, url, failed, reason}, ...]
Tickets on the board. Call this to get ids; pass id to SEND_TICKET.
`failed` is `1` when the newest order errored, and `reason` is the short cause.
Empty when that tag is not hosted.

SEND_TICKET(tag_prefix, ticket_id) → bool
Dispatch one id from LIST_TICKETS. Same path as the row button: publish a WORK
hash and drop the row. False when the id is absent or the dispatch does not land.

CHANGE_TARGET_LABEL(tag_prefix, label) → bool
Point the target-label combo at `label`. A blank label becomes `agent-ready`.
Clears the board. The next POLL_REMOTE fetches that queue; this call does not.
False when that tag is not hosted.

POLL_REMOTE(tag_prefix)
Fetch labeled issues once. Callers own the schedule. A POLL or WILDCARD cable
is the usual caller; an orchestrator may call `poll_remote(tag_prefix)` directly.

</API>
<connections>

Sink for GIT
Sink for POLL
Source for WHATWHY 

</connections>
