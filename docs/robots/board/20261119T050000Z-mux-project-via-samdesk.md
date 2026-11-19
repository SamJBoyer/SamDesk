# Cable multiplexer project (#413), orchestrated through SamDesk

## Issue

Implement #413 (REPO / TARGET / COMMAND cables, the cable multiplexer, and the GhAccessNode and TicketDispatcher changes). The coding agents were run through SamDesk itself, driven over its MCP server, rather than dispatched by hand.

## Change

- Split #413 into GitHub Project 5 ("Cable multiplexer (#413)"), with sub-issues ordered in waves so parallel agents would not touch the same files. Wave 1: #416 vocabulary and #417 multiplexer. Wave 2: #418 REPO replaces GH. Wave 3: #419 TicketDispatcher modes. Then the follow-up #424.
- Graph `graphs/mux-build.json` (untracked), built entirely with MCP tools: GhAccessNode → TicketDispatcher (label `mux`) and MergeResolver → WorkStage ← Model (`grok-4.7 context=500k reasoning_effort=xhigh fast=false`), and WorkStage → CursorCloudFactory. After #422 the GhAccessNode TARGET (branch `dev`) is cabled into the dispatcher's TARGET sink.
- Each wave was labelled `mux`, polled and sent with `call_action` (`POLL_REMOTE`, `LIST_TICKETS`, `SEND_TICKET`), and followed with the factory's `LIST_RUNNING_CLOUD_AGENTS` / `LIST_COMPLETED_ORDERS`. PRs #420–#423 and #425 were reviewed and merged on GitHub, CI was checked on `dev` after each merge, and the canvas was restarted on the merged code before the next wave.
- Direct fixes on `dev`: `6fc654b` restored `docs/humans/design.md` and `ROBOTS.md`, which #420 had edited against `AGENTS.md`; the suggested wording is in PR #420. `ce2f1c6` made the multiplexer mark table use the renamed kinds (#421 predated #416), with a coverage test.

## Notes

- Live checks after restarts: a graph saved with `whatwhy`/`where` reloads as `work_order`/`task`, and `gh` reloads as `repo`. A WORK hash sent with TARGET cabled carries `ref: dev`. With TARGET unplugged the status line reads "WORK_ORDER mode · factory picks the branch".
- #423 first filled a missing TARGET with GitHub's default branch (`main` here). The brief for #419 said "the default branch" without saying whose. #424/#425 reverted to an empty `ref`. Name the branch source explicitly in future briefs.
- MCP `wait(status_contains=...)` matches any text on the node's face, including combo values. Waiting for "mux" matched the label combo before the fetch finished. Wait for status-line words such as "issue(s)".
- MergeResolver shows "No Git connection" until its first poll, even with a REPO cable seated. That is just its idle wording.
