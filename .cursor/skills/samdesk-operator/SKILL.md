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

1. `list_graphs` first: **which graphs have a running runner?** Every graph tool takes a required `graph` (the graph's name, the file stem in the graphs home) and every result names the graph it acted on, so the human switching the canvas to another graph never redirects you. A graph that is unknown or not running is refused with the list of running ones. `open_graph(graph)` starts a saved graph's runner, `new_graph(graph)` creates and starts an empty one, `close_graph(graph)` stops it (the file stays). A runner owns its graph and writes the file on every edit, so there is nothing to "discard" and nothing to save before switching; `save_graph(graph)` also captures parameter values that actions changed, and `save_graph(graph, name=<copy>)` writes a copy under another name (not started).
2. `list_catalog` gives node names, pins, parameters and actions. Node names change (TicketDispatcher→IssueSelector, TestDispatcher→BranchSelector, WorkStage→TaskStage); trust the catalog, not memory.
3. `add_node` (always with a human `nickname`), `connect`, `set_parameters`, then `arrange`.
4. `describe_graph`: **"Needs attention" must be empty before you dispatch.** It catches a dead factory back-end before you spend money.
5. `save_graph`. `screenshot(graph)` is the one tool that needs the canvas: it works only while the canvas is viewing that graph (any other graph is refused, naming the one on screen; MCP never switches the canvas view). Ask the human to view the graph (Supervisor > graphs > view) when you need the picture; otherwise trust `describe_graph`.

**Standard dispatch graph:** Pulse → Issue Selector WHEN (and → MergeResolver WHEN). GhAccessNode REPO → Issue Selector and MergeResolver; GhAccessNode TARGET (BRANCH=`dev`) → Issue Selector TARGET. Issue Selector WORK_ORDER and MergeResolver WORK_ORDER → Task Stage ← Model. Task Stage TASK → CursorCloudFactory. Always include the Pulse (0.05 to 3600 s), so the graph shows how tickets arrive.

## Plan before dispatching

1. Read the issue fully, including its images: `gh auth token` works as `Authorization: token …` for `github.com/user-attachments/assets/<id>`. Images often settle ambiguities the text leaves.
2. Create a GitHub Project and one sub-issue per bounded piece. Each sub-issue is a standalone brief for a coding agent: goal, pins/API, behaviour, what must keep working (old saved graphs load), tests required, "follow AGENTS.md, do not edit `docs/humans/` or `ROBOTS.md`", open the PR into `dev`. Paste the relevant images.
3. **Waves by file overlap.** Pieces touching the same node package or shared file run in different waves. Renames go early; integration tests go last.
4. **Name every source** in a brief. "The default branch" cost a fix ticket: whose default? Write down each judgment call you make on the human's behalf and point it out to them.
5. Give the project a label, and put it only on the current wave's issues, so the board shows exactly what's ready.

## Dispatch

1. Label the wave. `call_action` → Issue Selector `POLL_REMOTE`.
2. **Wait for the poll, then confirm with `LIST_TICKETS`.** `wait(graph, member_id, status_contains=…)` matches the member's published status line only (#428), so it is safe for "N agent-ready issue(s)"; `text_contains` matches anywhere in the published state. Then `LIST_TICKETS` until the expected ids appear (about 4 s apart, up to 60 s). `call_action` returns the method's real value, so list actions work.
3. `SEND_TICKETS(ticket_id)` per issue. Sends are external actions that can start a paid agent downstream; say so to the human. The external ones are: Issue Selector `SEND_TICKETS`, Branch Selector `SEND_TICKETS`, MergeResolver `SEND_TICKET`, Task Stage `STAMP`, Pulse `PULSE` (it fires every cabled node's trigger), Issue Builder `FILE_ISSUE`, the factory `ABORT_CLOUD_AGENT`, and CursorRemoteFactory `abort_cloud_agent` and `select_available_remote`. `list_actions` shows the flag; `tests/test_external_action_flags.py` pins it.
4. Check the factory's `LIST_QUEUED_ORDERS` and `LIST_RUNNING_CLOUD_AGENTS`. The factory launches one at a time; "queued" is normal.

## Watch

- Poll the factory's `LIST_RUNNING_CLOUD_AGENTS` and `LIST_COMPLETED_ORDERS` every minute or two, in a background job that emits one line per finished order. Set `PYTHONIOENCODING=utf-8` on Windows, because titles contain "→". Each completed row is `{order_id, title, status, pr_url, issue}`: read the PR from `pr_url` (#461, fixed).
- **Factory actions address a member of a named graph** (`graph` + `member_id`), whatever the canvas shows. A call that times out says the outcome is unknown: read the node (`read_node`) before repeating it, and never repeat `call_action` blindly. Watch GitHub for the PR too (`gh pr list --search "<title> in:title"`); the agent keeps running in Cursor's cloud either way.

## Review and merge

1. A finished order opens a PR into `dev`. Read the description, the file list and the core diff. Check: does it match the brief? Does it touch `docs/humans/`, `ROBOTS.md` or root `README.md` (not allowed; restore and file a ticket)? Any unexpected scope?
2. **Merge only when every check is `pass` AND GitHub says `MERGEABLE`.** "Mergeable" only means no textual conflict (#450). Use `gh pr checks <n> --watch`, then check every bucket.
3. A conflict goes to SamDesk's MergeResolver: `POLL_REMOTE`, `LIST_TICKETS`, `SEND_TICKET <pr>`. It runs a merge-fix agent on the PR's branch. After the fix, check that the resolution kept both sides (for example, registrations in `samdesk_contracts/chrome.py`).
4. A PR that branched before a fix landed: `gh pr update-branch <n>` reruns CI on the fixed base. Never push empty commits.
5. After merging, wait for CI on `dev` to pass before the next wave starts from it.
6. **Restart the canvas** (`docker restart samdesk-canvas`) to load merged code, **only when no agent is in flight**. Then live-check: `list_graphs`, `get_graph(graph)`, `describe_graph(graph)`, and saved graphs reloading under renamed nodes.
7. If the PR didn't say "Closes #N", close the sub-issue with a link to the PR.

## Record

- Every discovery is a ticket: bugs found in review, spec gaps, tool quirks, process mistakes (yours included). Fixed already? File it closed, linking the commit. Fixes go through tickets dispatched with SamDesk, not direct commits.
- At the end, write a board card in `docs/robots/board/`: what landed, judgment calls, mistakes, open questions for the human.
- Leave closing the parent issue to the human.

## No native MCP tools in your session

If your session started before the SamDesk MCP server was approved, do not write a shim. Use `tools/scripts/samdesk_mcp.py` (needs the `mcp` package from the repo `.venv`; `--url` or `SAMDESK_MCP_URL` overrides the default endpoint):

```
python tools/scripts/samdesk_mcp.py list                                   # one line per tool
python tools/scripts/samdesk_mcp.py call get_graph --args '{"graph": "bug-intake"}'   # graph tools need "graph" (file stem)
python tools/scripts/samdesk_mcp.py call add_node --args-file args.json    # a JSON object incl. "graph"; PowerShell-safe
python tools/scripts/samdesk_mcp.py call screenshot --args '{"graph": "bug-intake"}' --image-out shot.png   # images are saved, the path is printed
```

`--json` prints the structured result. The exit status is non-zero when a tool returns an error or the server is unreachable. Stdin is read only with `--args -`. See the script's docstring.

## Known quirks (check whether they're fixed before working around them)

Check each against GitHub (`gh api repos/SamJBoyer/SamDesk/issues/<n> --jq .state`) before relying on it. Issues labelled `samdesk-heal` are the open list.
- **`close_graph` stops the graph's factory back-ends.** That ends the follow-up of every in-flight agent: no PR detection, no `Closes #N`, no completed state, although the agent keeps running remotely. Close a graph only when no agent is in flight.
- **Worker-backed actions return `None`.** `POLL_REMOTE` and `FILE_ISSUE` hand the work to a worker and return at once. Confirm the effect with `wait` (`status_contains`) or `read_node`, never from the `call_action` result.
- **Graph-level faults** (a node that will not start, a cable refused, an action that errors) are in `get_logs node='runner-<graph>'`. A back-end's own log is `get_logs node='<BackendName>'`.
- A node may change a parameter value it is given (Pulse clamps `TIMER_SEC` to 0.05..3600 s). `add_node` and `set_parameters` return the effective `parameters` and `adjusted`; read them.
- A container restart can leave tracked graphs dirty in git (`docs/bugs/container_restart_rewrites_tracked_graphs.md`); restore them with git if so.

When SamDesk itself looks broken, load **samdesk-self-heal**.
