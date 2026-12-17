# Test Dispatcher

## Issue

Ticket Dispatcher lists labeled issues. Merge Resolver lists pulls GitHub marks unmergeable. Nothing listed every open pull and sent a skill from this checkout as the request.

## Change

- `source/nodes/TestDispatcher` is the gate. Catalog name `TestDispatcher`. Title `TEST DISPATCHER`, caption `15   skill`, orange costume shared with Ticket Dispatcher and Merge Resolver.
- Pins: GH sink, WHEN sink, WHATWHY source. The skill combo and `MAX_DEPTH` sit on the whatwhy row. The When sink stays on the title row and the GH sink stays on the status row, the same seating as Ticket Dispatcher. Stacking both sinks on empty rows puts them on the same pixels.
- The combo lists directories under this checkout's `.cursor/skills` that contain `SKILL.md`. `SELECT_SKILL(tag_prefix, name)` points it. `SKILL` is the saved parameter. `MAX_DEPTH` is the same cap as the other gates (default 2, limit 20).
- `POLL_REMOTE` lists open pulls through `list_open_prs`. Mergeability is not read. A row with no head branch stays visible and its button stays disabled.
- Pressing a row (`ticket_btn_<n>`) publishes WHATWHY. `what` / `repo_url` is the cabled repo. `why` / `instructions` is the text of the selected `SKILL.md`. `ref` is that pull's branch. `issue` is its number. The row leaves until the next poll, which shows the pull again while it is still open.
- `list_open_prs` is the unfiltered pull list in `samdesk_contracts.human_gate`. FakeGh treats a missing `base` query as every base, which is what that call sends. `list_merge_prs` still sends `base`.

## Notes

The sketch names `send_tickets(ticket_id)`. The method is `send_ticket`, one id, matching the other gates.

`docs/robots/ROBOTS.md` was not edited. Layout checks for `empty`, `one`, `many`, and `long` at 1x and 2x passed in-process. `pytest -m canvas` under pytest-forked exits 3 here for this node and for Ticket Dispatcher.
