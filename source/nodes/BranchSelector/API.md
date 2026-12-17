<API>

SET_PR_BOX(tag_prefix, value) → bool
Check or clear the PR filter. Checked, the board lists only branches with an
open pull request and Green and Red can be selected. Cleared, the board lists
every branch and Green and Red are disabled. False when that tag is not hosted.

SET_GREEN_BOX(tag_prefix, value) → bool
With PR checked, keep pulls GitHub marks mergeable. False while PR is off,
or when that tag is not hosted. A stored check is left as it was.

SET_RED_BOX(tag_prefix, value) → bool
With PR checked, keep pulls GitHub marks conflicting. False while PR is off,
or when that tag is not hosted. A stored check is left as it was.

LIST_TICKETS(tag_prefix) → [{id, branch, pr, mergeable}, ...]
Branches on the board after the filters. `id` is the branch name. `pr` is the
open pull's number, or null. `mergeable` is true, false, or null while GitHub
is still scoring. Empty when that tag is not hosted.

SEND_TICKETS(tag_prefix, ticket_id) → bool
Highlight `ticket_id`, broadcast it on TARGET, then fire WHEN once. Same path
as the row press. `ticket_id` is an `id` from LIST_TICKETS. False when that
branch is not on the board.

HIGHLIGHT_TICKET(tag_prefix, ticket_id) → bool
Highlight `ticket_id` and put it on TARGET. WHEN does not fire, so nothing is
sent: a Work Stage downstream shows the branch as its TARGET and waits for a
WHEN. The row's right-click is this call. The highlight survives a runner
restart, and is put on TARGET again when the runner starts. False when that
branch is not on the board.

POLL_REMOTE(tag_prefix)
Fetch branches and open pull requests once. Callers own the schedule. A WHEN
cable is the usual caller.

</API>
<connections>

Input for REPO
Input for WHEN
Output for TARGET
Output for WHEN

</connections>
