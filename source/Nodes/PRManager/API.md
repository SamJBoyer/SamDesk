<API>

LIST_TICKETS(tag_prefix) → [{id, title, pr_url, repo_url, pulled}, ...]
Mergeable pulls on the board. `id` is the pull number. Pass it to OPEN_PR,
PULL, VSCODE, CURSOR, REJECT, and DISMISS. `pulled` is `1` when the row has
a checkout. Empty when that tag is not hosted.

OPEN_PR(tag_prefix, ticket_id) → bool
Open this pull request in the browser. False when the id is absent or the
browser does not open.

PULL(tag_prefix, ticket_id) → bool
Clone this pull request into Scope. True when the pull was queued on that row.

VSCODE(tag_prefix, ticket_id) → bool
Open the checkout in VS Code. Pulls first when the row has no checkout.
True when the editor opened or the pull was queued.

CURSOR(tag_prefix, ticket_id) → bool
Open the checkout in Cursor. Pulls first when the row has no checkout.
True when the editor opened or the pull was queued.

REJECT(tag_prefix, ticket_id) → bool
Close this pull request on GitHub. True when the close was queued on that row.

DISMISS(tag_prefix, ticket_id) → bool
Hide this pull request on the board. False when the id is absent.

POLL_REMOTE(tag_prefix)
One mergeable-PR refresh. Callers own the schedule — frequency, backoff, and
when to run. PR Manager does not poll on a timer, at startup, or while idle.
A POLL or WILDCARD cable is the usual caller; an orchestrator may call
`poll_remote(tag_prefix)` directly.

</API>
<connections>

Sink for GIT
Sink for POLL

</connections>
