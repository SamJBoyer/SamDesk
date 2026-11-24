<API>

LIST_TICKETS(tag_prefix) → [{id, title, url, branch, base, fixing}, ...]
Conflicting pulls on the board. Call this to get ids; pass id to SEND_TICKET.
`fixing` is `1` while a dispatch for that pull is still in hand.
Empty when that tag is not hosted.

SEND_TICKET(tag_prefix, ticket_id) → bool
Send one id from LIST_TICKETS to fix that pull on its own branch. Same path as
the row button. False when the id is absent, already fixing, or the dispatch
does not land.

POLL_REMOTE(tag_prefix)
Fetch conflicting pulls once. The cabled TARGET branch is the base. With no
TARGET, a blank one, or a TARGET that is `#N` or an issue URL, the fetch lists
every base. Callers own the schedule. A WHEN cable is the usual caller; an
orchestrator may call `poll_remote(tag_prefix)` directly.

</API>
<connections>

Input for REPO
Input for TARGET
Input for WHEN
Output for WORK_ORDER

</connections>
