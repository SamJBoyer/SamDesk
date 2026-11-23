---
name: samdesk-operator
description: >-
  Instruction manual for an agent orchestrating work through SamDesk: connecting
  over MCP, planning a GitHub issue into a project and waves, building a dispatch
  graph, sending tickets to factory agents, watching runs, reviewing and merging
  PRs, and recording what was learned. Use when asked to implement an issue "using
  SamDesk", to dispatch or orchestrate agents with SamDesk, or to operate its MCP
  server. If SamDesk itself seems to misbehave, also load samdesk-self-heal.
---

# Operating SamDesk as an orchestrator

## What SamDesk is for

SamDesk is a **harness for an orchestrator**, not an orchestrator. You (or the human) decide what happens; SamDesk gives you a small toolset the human understands and leaves every step on GitHub. Two rules follow:

- **Stay inside the toolset** (`AGENTS.md` → `<orchestrators>`): SamDesk's MCP tools, `gh` for GitHub chores, the stack scripts and container restarts. Need something else? Stop and tell the human; it may become a SamDesk feature.
- **Code is cheaper than intent.** Every fix, spec correction and discovery becomes a GitHub issue. Never fix silently. The ticket history is what a future PRD is built from.

## Connect

1. Stack up: `python tools/scripts/up.py` (or `launch.py`). `docker ps` shows `samdesk-canvas` as `healthy`. The human watches the canvas at http://127.0.0.1:8082.
2. MCP server: `http://127.0.0.1:8765/mcp` (Streamable HTTP). Claude Code finds it via the repo's `.mcp.json`. If your session started without it, use the Python SDK from the repo `.venv`:
   ```python
   import asyncio
   from mcp import Client
   async def call(tool, **args):
       async with Client("http://127.0.0.1:8765/mcp") as c:
           return await c.call_tool(tool, args)
   ```
   Write calls as small Python scripts, not shell one-liners; JSON through PowerShell quoting breaks.
3. Read `source/engine/samdesk_engine/mcp/README.md` once. Every tool explains itself in its description, and its errors list the valid arguments.

## The graph loop

1. `get_graph` first: **which graph is open, and is it dirty?** The human may be using the canvas. Never discard their work: `save_graph(name=<copy>)` before `new_graph` or `open_graph`.
2. `list_catalog` gives node names, pins, parameters and actions. Node names change (TicketDispatcher→IssueSelector, TestDispatcher→BranchSelector, WorkStage→TaskStage); trust the catalog, not memory.
3. `add_node` (always with a human `nickname`), `connect`, `set_parameters`, then `arrange`.
4. `describe_graph`: **"Needs attention" must be empty before you dispatch.** It catches a dead factory back-end before you spend money.
5. `screenshot` to check it reads well, then `save_graph`.

**Standard dispatch graph:** Pulse → Issue Selector WHEN (and → MergeResolver WHEN). GhAccessNode REPO → Issue Selector and MergeResolver; GhAccessNode TARGET (BRANCH=`dev`) → Issue Selector TARGET. Issue Selector WORK_ORDER and MergeResolver WORK_ORDER → Task Stage ← Model. Task Stage TASK → CursorCloudFactory. Always include the Pulse (max 60 s), so the graph shows how tickets arrive.

## Plan before dispatching

1. Read the issue fully, including its images: `gh auth token` works as `Authorization: token …` for `github.com/user-attachments/assets/<id>`. Images often settle ambiguities the text leaves.
2. Create a GitHub Project and one sub-issue per bounded piece. Each sub-issue is a standalone brief for a coding agent: goal, pins/API, behaviour, what must keep working (old saved graphs load), tests required, "follow AGENTS.md, do not edit `docs/humans/` or `ROBOTS.md`", open the PR into `dev`. Paste the relevant images.
3. **Waves by file overlap.** Pieces touching the same node package or shared file run in different waves. Renames go early; integration tests go last.
4. **Name every source** in a brief. "The default branch" cost a fix ticket: whose default? Write down each judgment call you make on the human's behalf and point it out to them.
5. Give the project a label, and put it only on the current wave's issues, so the board shows exactly what's ready.

## Dispatch

1. Label the wave. `call_action` → Issue Selector `POLL_REMOTE`.
2. **Poll `LIST_TICKETS` until the expected ids appear** (about 4 s apart, up to 60 s). Don't use `wait(status_contains=…)` for this: it matches dropdown text and stale status lines (#428).
3. `SEND_TICKETS(ticket_id)` per issue. Sends are external actions that launch paid agents; say so to the human.
4. Check the factory's `LIST_QUEUED_ORDERS` and `LIST_RUNNING_CLOUD_AGENTS`. The factory launches one at a time; "queued" is normal.

## Watch

- Poll the factory's `LIST_RUNNING_CLOUD_AGENTS` and `LIST_COMPLETED_ORDERS` every minute or two, in a background job that emits one line per finished order. Set `PYTHONIOENCODING=utf-8` on Windows, because titles contain "→".
- **Factory actions address a member of the open graph.** If the human switches graphs, your calls hit the wrong graph or fail. Check `get_graph` first; when the canvas is busy, watch GitHub for the PR instead (`gh pr list --search "<title> in:title"`). The agent keeps running in Cursor's cloud either way.

## Review and merge

1. A finished order opens a PR into `dev`. Read the description, the file list and the core diff. Check: does it match the brief? Does it touch `docs/humans/`, `ROBOTS.md` or root `README.md` (not allowed; restore and file a ticket)? Any unexpected scope?
2. **Merge only when every check is `pass` AND GitHub says `MERGEABLE`.** "Mergeable" only means no textual conflict (#450). Use `gh pr checks <n> --watch`, then check every bucket.
3. A conflict goes to SamDesk's MergeResolver: `POLL_REMOTE`, `LIST_TICKETS`, `SEND_TICKET <pr>`. It runs a merge-fix agent on the PR's branch. After the fix, check that the resolution kept both sides (for example, registrations in `samdesk_contracts/chrome.py`).
4. A PR that branched before a fix landed: `gh pr update-branch <n>` reruns CI on the fixed base. Never push empty commits.
5. After merging, wait for CI on `dev` to pass before the next wave starts from it.
6. **Restart the canvas** (`docker restart samdesk-canvas`) to load merged code, **only when no agent is in flight**. Then live-check: `get_graph`, `describe_graph`, and saved graphs reloading under renamed nodes.
7. If the PR didn't say "Closes #N", close the sub-issue with a link to the PR.

## Record

- Every discovery is a ticket: bugs found in review, spec gaps, tool quirks, process mistakes (yours included). Fixed already? File it closed, linking the commit. Fixes go through tickets dispatched with SamDesk, not direct commits.
- At the end, write a board card in `docs/robots/board/`: what landed, judgment calls, mistakes, open questions for the human.
- Leave closing the parent issue to the human.

## Known quirks (check whether they're fixed before working around them)

All are labelled `samdesk-heal` on GitHub. Check whether an issue is closed before working around it.
- `wait(status_contains)` returns early on dropdown text or a stale status (#428).
- Switching graphs stops the factory back-end mid-run: no `Closes #N` on the PR, and no completed state (#458).
- MCP tools act on whatever graph is open, with no guard against a human switching graphs (#459).
- `LIST_TICKETS` `url` holds the repo URL, not the issue's link (#460).
- `LIST_COMPLETED_ORDERS` has no PR URL; find the PR on GitHub by title (#461).
- Pulse clamps `TIMER_SEC` to 60 s without saying so (#462).
- `describe_graph` lists MergeResolver's open conflicts under "Needs attention" (#463), and MergeResolver reads "No Git connection" until its first poll (#464).
- If `output/logs/` is wiped while the canvas runs, back-end launches fail silently; restart the canvas (#465).
- Loading merged code means a container restart, which can reopen a different graph (#466).
- A container restart can leave tracked graphs dirty in git (`docs/bugs/container_restart_rewrites_tracked_graphs.md`); restore them with git if so.

When SamDesk itself looks broken, load **samdesk-self-heal**.
