# Work Stage node (WorkOrderStage)

## Issue

Part of #431, wave 2. Depends on wave 1: the old WorkStage was renamed to TaskStage, and saved graphs that say `WorkStage` or `work_stage` still load as TaskStage. This node cannot use that internal name. Its title is WORK STAGE. The catalog name is `WorkOrderStage`.

#431's cable list says `model / gh / whatwhy`. That list was copied from the old node. The sketch is the design: TARGET and COMMAND in, WORK_ORDER out, plus a REPO input. A WORK_ORDER is REPO + TARGET + COMMAND (#413). A branch-name TARGET does not say which repo.

## Change

- Package `source/nodes/WorkOrderStage`. Modules `work_order_stage_app`, `work_order_stage_node`, `work_order_stage_actions`. FE only. No public call. `API.md` says so; parity stays empty on both sides.
- Pins: REPO, TARGET, and COMMAND in (required), WORK_ORDER out (required). Orange costume, same pair as the dispatchers (`18   order`). Not the WORK cable color.
- Publish uses `dispatch_to_connected_sinks(..., pin="work_order")`, the Ticket Dispatcher path. One `WORK:<order_id>` hash per cabled sink. `what` and `repo_url` are the REPO (a GitHub URL is stored as `https://github.com/owner/repo`). A branch TARGET is `ref`. A TARGET that is `#N` or an issue URL (`/issues/<number>`) is the issue to act on: `issue` is the number, and `instructions` start with `Act on #N` before the command. A branch whose name contains `issues/` stays a ref. `title` is the command's first non-empty line. `instructions` are the command. `auto_pr` is true.
- Publish only when all three are non-empty and the trio differs from the last one that reached a listener. The same values again publish nothing. An undelivered post is not retried for that trio. No sink says `no sink` and waits until a sink is seated. COMMAND sources commit text, so this does not run on keystrokes.
- The face is five label rows. Each input shows `role  value`, or `role  missing`. One gap says `needs command` (or repo, or target). Several say `waiting`; the rows still name themselves. After a publish the status is `sent HH:MM`. A value that does not fit the row becomes a shorter word; the tooltip keeps the whole string. `work_order` is right-aligned so it sits by the output pin.
- `canonical_node_name` was not changed. `WorkStage` still means TaskStage.

## Notes

`docs/robots/ROBOTS.md` was not edited.

Headless pytest: 1083 passed. Canvas pytest under Xvfb: 364 passed, 1 skipped (the known Dear PyGui context skip). `cursor-sdk` has to be installed for `test_prompt_payload_inlines_picture_bytes`; without it that test errors instead of skipping.
