<API>

LIST_TICKETS(tag_prefix) → [{id, title, url, branch, base}, ...]
Open pull requests on the board. Call this to get ids; pass id to SEND_TICKET.
Empty when that tag is not hosted.

SEND_TICKET(tag_prefix, ticket_id) → bool
Dispatch one id from LIST_TICKETS. Same path as the row button. The work order
carries the cabled repo as what and the selected skill file as why.
False when the id is absent, the pull has no branch, no skill is selected,
or the dispatch does not land.

SELECT_SKILL(tag_prefix, name) → bool
Point the skill combo at `name`. `name` is a directory under this repo's
`.cursor/skills` that contains `SKILL.md`. False when that tag is not hosted
or that skill is not on disk.

POLL_REMOTE(tag_prefix)
Fetch open pull requests once and refresh the skill list. Callers own the
schedule. A WHEN cable is the usual caller.

</API>
<connections>

Sink for REPO
Sink for WHEN
Source for WORK_ORDER

</connections>
