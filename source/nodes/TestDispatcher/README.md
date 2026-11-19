# Test Dispatcher

A person sends a local skill at an open pull request.

The repo URL comes from a REPO sink. The skill combo lists directories under
this checkout's `.cursor/skills` that contain `SKILL.md`. The choice is saved
as `SKILL`. A WHEN sink (`poll_remote`) fetches open pull requests when a
WHEN cable fires and refreshes that list. There is no timer. Changing the repo
cable clears the board. A poll result is applied only for the URL it was
fetched for.

Pressing a row publishes a WORK hash on the work_order cable. `what` / `repo_url` is the cabled
repo. `why` / `instructions` is the text of the selected `SKILL.md`. `ref` is
that pull request's branch, `issue` is its number, and `fixes_pr` is the same
number, so a pull whose head is `dev` or `main` is not mistaken for a new-pull
order. The row leaves the board, and stays off it while that pull and skill are
in hand: this node remembers what it sent (15 minutes, `INFLIGHT_TTL_SEC`, or
until its run ends) and, when Redis is readable, also looks for a live
`CLOUDRUN` / `REMOTERUN` or a `CLOUDQUEUE` order for the pull and the skill. A
finished run releases it, and another skill can still be sent. A dispatch with
nothing listening (`WorkUndelivered`) leaves the row on the board.

`MAX_DEPTH` matches Ticket Dispatcher and Merge Resolver (default 2, limit
20). The well reserves that many rows, then scrolls.

GitHub reads live in `samdesk_contracts.human_gate.list_open_prs`.
