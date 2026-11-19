# End-to-end chains for the new nodes

## Issue

Part of #431, wave 3. Depends on the other #431 nodes already on `dev`: Task Stage (WHEN releases one TASK), Work Stage (`WorkOrderStage`), Issue Selector, Branch Selector, Cursor Skill, and Freehand Command. Nothing had clicked those nodes together on the canvas. WHEN and the WORK_ORDER can arrive in either order, and Task Stage's listener was sharing its Redis client with that WHEN.

## Change

- `tests/test_composed_chains.py` builds each chain on the canvas harness and clicks the real widgets. Fakes are `fake_gh`, `FakeCloudFactory`, and `redis_client`.
  - Skill on a branch: GhAccessNode REPO into Branch Selector, Cursor Skill, and Work Stage. Branch Selector TARGET into Cursor Skill and Work Stage. Cursor Skill COMMAND into Work Stage. Work Stage WORK_ORDER into Task Stage, Model into Task Stage, TASK into CursorCloudFactory, Branch Selector WHEN into Task Stage WHEN. Click the branch, select the skill, click the branch again. One TASK: `ref` is the branch, `instructions` are the skill text (one path line, then `SKILL.md`).
  - Freehand on an issue: Issue Selector in TARGET mode (the ring is clicked twice before the TARGET cable, because a mux click cuts output cables) into Work Stage TARGET, Freehand Command into COMMAND, GhAccessNode REPO into both the selector and Work Stage, Issue Selector WHEN into Task Stage. Commit with the prompt's Ctrl+Enter handler, click the issue. One TASK: `instructions` are `Act on #N` plus the prompt, and `issue` is that number. The row stays.
  - Classic path: Issue Selector left in WORK_ORDER mode, WORK_ORDER into Task Stage, WHEN left open, TASK into the factory. The issue body is the instructions. The row leaves.
  - Ordering: for the skill chain and the issue chain, one run holds the order (the pulse is older than `ARM_SEC` before the command exists, so the next click releases it) and one run lets the work order arrive inside the armed window. Each releasing click adds one launch and leaves nothing held. A later pump does not add another.
- Work Stage will not publish without REPO. The chains cable GhAccessNode's REPO into it. That pin is not optional.
- Task Stage no longer sends from `stamp`. A WHEN on the frame thread only appends the held order to `_pending` (or arms the window). `_pump` calls `_flush_pending` on the listener thread, which owns the Redis client. `stamp` used to call `_emit` while that thread was blocked in `FieldInbox.drain` on the same client. `tests/test_task_stage_release.py` fires `stamp` from another thread, eight times, alternating order-first and WHEN-first, and asserts one task each. The next order waits.
- `tools/scripts/mcp_demo.py` builds the composed chain (Repo, Branch, Skill, Order, Stage, Coder, Cloud agents; 10 cables) instead of Pulse → Issue Selector. The direct WORK_ORDER path is named in the docstring and in the `build_workflow` prompt, not drawn.
- `build_workflow` tells the agent both paths, and that WHEN and the work order may arrive in either order. `describe_graph` cable phrases do not name TicketDispatcher, TestDispatcher, or WorkStage. The Model summary it prints used to say "work stages"; it now says Task Stage. TASK pin descriptions on CursorCloudFactory, CursorRemoteFactory, and Switch, and the WORK_ORDER outs on Issue Selector and Merge Resolver, now say Task Stage. Merge Resolver's missing-sink tooltip says "cable work_order into Task Stage".
- `source/contracts/README.md` and `source/contracts/redis/README.md` describe who publishes a WORK hash and how Task Stage's WHEN window releases one TASK.
- READMEs: Work Stage's hash is the Issue Selector contract. Issue Selector's undelivered line and CursorCloudFactory's sink line name Task Stage. Alias sentences were left: `WorkStage` still loads as TaskStage, and Branch Selector's README still says it used to be Test Dispatcher.

## Graphs

`tests/test_tracked_graphs.py` passed. Every tracked file under `graphs/` and `graphs/modules/` still resolves through `canonical_node_name`, and the model hosts every member. Nothing was re-saved. `graphs/mcp-demo.json` is still the older Pulse → Issue Selector graph; the demo script builds a new `mcp-demo` when it runs and does not require that file to change.

## What `docs/humans/` and `docs/robots/ROBOTS.md` now get wrong

Not edited.

`docs/humans/features.md`

- "Combine who, what, when, why into a work order | work stage" is Task Stage. Work Stage (`WorkOrderStage`) joins REPO, TARGET, and COMMAND. It has no model input.
- "Take a git issue as a what | work dispatcher" is Issue Selector. WORK_ORDER mode still sends the issue as the command. TARGET mode sends `#N`. COMMAND mode sends the title and body. Those two do not claim the ticket. A press that sends fires WHEN.
- "switch WORK_ORDERS to different factory nodes" — Switch routes a TASK cable.
- The table does not mention Cursor Skill, Freehand Command, Branch Selector, or the composed chain (TARGET + COMMAND → Work Stage → Task Stage, WHEN releases one TASK).

`docs/humans/design.md`

- A WORK_ORDER is described as who, what, when, and why, with where left to the factory. A WORK_ORDER is repo + target + command. Task Stage adds who, when, where, and why and hands the factory a TASK.

`docs/robots/ROBOTS.md`

- TicketDispatcher, TestDispatcher, and WorkStage are still written up as the live nodes, with paths `source/nodes/TicketDispatcher`, `source/nodes/TestDispatcher`, and `source/nodes/WorkStage`. Those packages are gone. The names are aliases: TicketDispatcher → IssueSelector, TestDispatcher → BranchSelector, WorkStage → TaskStage.
- Gh Access is still a GH out pin into TicketDispatcher and TestDispatcher via `connected_gh_url`. The pin is REPO. Sinks include Issue Selector, Branch Selector, Cursor Skill, and Work Stage.
- The WorkStage section still says WHATWHY in, WHERE out, and face words trigger / model / ticket. Task Stage takes WHEN, MODEL, and WORK_ORDER, and sends TASK. WHEN holds the newest unsent order, or arms for `ARM_SEC` (2 s) when the pulse arrives first. The listener thread sends; `stamp` does not touch Redis.
- CursorCloudFactory "orders arrive from WorkStage on the WHERE pin." They arrive from Task Stage on TASK.
- The board-node paragraph still groups TicketDispatcher and TestDispatcher and says a test patches `connected_gh_url`.
- The Ticket Dispatcher section is the old single work-order output. The Test Dispatcher section still sends a local skill as WHATWHY and holds the row. That path is Branch Selector TARGET plus Cursor Skill COMMAND plus Work Stage.
- The WORK section still says TicketDispatcher, TestDispatcher, and WorkStage publish WHATWHY, and that the channel is the work stage for WHATWHY and the factory for WHERE. Issue Selector (WORK_ORDER mode), Merge Resolver, and Work Stage publish the hash. Task Stage forwards one TASK. One WHEN, one TASK.

## Notes

`docs/robots/ROBOTS.md` was not edited. Headless pytest: 1089 passed. Canvas pytest under the display: 371 passed, 1 skipped (the known Dear PyGui context skip). `tests/test_composed_chains.py` passed five times in a row.
