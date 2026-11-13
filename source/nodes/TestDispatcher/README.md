# Test Dispatcher

A person sends a local skill at an open pull request.

The repo URL comes from a GH sink. The skill combo lists directories under
this checkout's `.cursor/skills` that contain `SKILL.md`. The choice is saved
as `SKILL`. A WHEN sink (`poll_remote`) fetches open pull requests when a
WHEN cable fires and refreshes that list. There is no timer. Changing the gh
cable clears the board. A poll result is applied only for the URL it was
fetched for.

Pressing a row publishes a WHATWHY hash. `what` / `repo_url` is the cabled
repo. `why` / `instructions` is the text of the selected `SKILL.md`. `ref` is
that pull request's branch, and `issue` is its number. The row leaves the
board until the next poll, which shows the pull again while it is still open.

`MAX_DEPTH` matches Ticket Dispatcher and Merge Resolver (default 2, limit
20). The well reserves that many rows, then scrolls.

GitHub reads live in `samdesk_contracts.human_gate.list_open_prs`.
