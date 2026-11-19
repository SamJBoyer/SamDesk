# New nodes and revisions (#431), orchestrated through SamDesk

## Issue

Implement #431: Freehand Command and Cursor Skill (COMMAND sources), TicketDispatcher → Issue Selector and TestDispatcher → Branch Selector with explicit WHEN outputs, WorkStage → Task Stage with a WHEN release, and a new Work Stage (REPO + TARGET + COMMAND → WORK_ORDER).

## Change

- GitHub Project 6, sub-issues #432–#438, worked in waves by file overlap. Wave 1: #432, #433, #434. Wave 2: #435, #436, #437. Wave 3: #438 end-to-end chains. Fix ticket #446. Lesson ticket #450 (closed).
- Dispatched from graph `graphs/n431-build.json` (untracked): Pulse (60 s, its maximum) → Issue Selector / MergeResolver WHEN; GhAccessNode REPO + TARGET (`dev`) → Issue Selector; → Task Stage ← Model (`grok-4.7 context=500k reasoning_effort=xhigh fast=false`) → CursorCloudFactory. Issues were labelled `n431` one wave at a time.
- Merged: #439 #440 #441 #443 #444 #445 #447 #449 #454. Two merge conflicts (#441, #447) were fixed through SamDesk's MergeResolver (`merge-fix-pr-*` runs).
- Judgment calls written into the tickets: the new Work Stage's internal name is `WorkOrderStage`, because legacy `WorkStage` must load as TaskStage; Work Stage got a REPO input (questioned by the owner, see Notes); Task Stage holds and releases on WHEN, keeps send-on-arrival when WHEN is unwired, and uses a 2 s armed window; Freehand commits only on Ctrl+Enter or INSERT_PROMPT; Issue Selector keeps TARGET in, CHANGE_TARGET_LABEL and POLL_REMOTE; Branch Selector drops the old skill-dispatch logic.

## Notes

- **Merge-gate mistake:** #443 was merged with a failing canvas job, because the merge step checked `mergeable`, not CI. `dev` went red until #445 (a test-timing fix from a Cursor agent not dispatched by SamDesk) and #449 (the product fix: addressing cables publish their sink snapshot when seated or cut, so an MCP `connect` followed at once by an action no longer drops the order). Merges have since gone through a guard requiring every check green. See #450.
- #454 found a second real race: Task Stage released on the frame thread while its listener blocked on the same Redis client. The release is now queued and sent by the listener.
- **Open question from the owner:** the Work Stage REPO input is not in #431's design. The proposed alternative is a self-describing TARGET (a branch URL or issue URL), which would change the TARGET contract in GhAccessNode, Branch Selector and Issue Selector. Not decided at the time of writing.
- The canvas was switched to `mux-test` twice during the run (by the owner). Watching the factory node by member id then reads the wrong graph. Watch GitHub for the PR instead, or check which graph is open first.
- `wait(status_contains=...)` also returned early on a stale status line (#428, #450). The dispatch script now polls LIST_TICKETS for the expected ids.
- Untracked `__pycache__` folders remain under `source/nodes/{TestDispatcher,TicketDispatcher,WorkStage}`. They are harmless.
