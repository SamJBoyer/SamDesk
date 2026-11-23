# Root strategy

Follow `docs/policies/root-strategy.md`.

# DOCSTRUCT

Follow `docs/policies/docstruct.md`.

## Existing notes

<entry-point>

This project is named "SamDesk" 

SamDesk uses a Dear PyGui canvas that manages modular front-end and back-end nodes to create custom agentic workflows. SamDesk runs inside a docker container and streams UI to a web 
browser using selkies. 

</entry-point>
<files>

Obey the doc's rules: 

`docs/robots/ROBOTS.md` is the agent-curated list of notes for this repo to reference at your discretion. Never edit it unless specifically asked. Special agents consolidate board notes into `ROBOTS.md`.
When you finish a task, write a new card under `docs/robots/board/`. Do not edit an existing card.
A bug note or checklist that says "update `ROBOTS.md`" means "write a board card" unless that issue is a synthesis issue.
Every file in `docs/humans/` is human-curated. Read those files. Do not modify them beyond spelling and grammar.
Place bugs you notice in `docs/bugs/`.

Do not edit `AGENTS.md` unless a human asks.
Root `README.md` is human-facing. Do not edit it.
Before testing, read the test harness notes in `docs/robots/ROBOTS.md`.

When implementing or modifying a node, read `docs/policies/node-style.md` before editing.

Overview of code implementation: 
- canvas: `source/canvas/` runs the canvas that integrates the nodes.
- Nodes: `source/Nodes/` contains each node and its implementation. Read each node's README.md before editing, and follow `docs/policies/node-style.md`. Some nodes are both front-end and back-end. Place front-end and back-end code in the right modules for that package. Productivity nodes stay separate packages with their own entry points. Read `source/Nodes/CursorCloudFactory/README.md` and `source/Nodes/CursorRemoteFactory/README.md` before touching the factory.
- contracts: `source/contracts/` contains shared contracts between modules. If a contract is modified or added, reflect it in contracts.
- tests: `tests/` contains the tests.
- scripts: `tools/scripts/` contains helper scripts.
- Developer intent: `docs/design.md`
- feature list: `docs/features.md`

</files>

<orchestrators>

An orchestrating agent drives SamDesk from outside it, usually over the MCP server at `http://127.0.0.1:8765/mcp`, to dispatch work to coding agents. SamDesk exists to keep that orchestration in a toolset the human understands, and to leave every step recorded on GitHub. The manual is the `samdesk-operator` skill (`.cursor/skills/samdesk-operator/SKILL.md`). Read it before orchestrating.

Allowed:
- SamDesk's MCP tools: build and edit graphs, poll and dispatch tickets, watch factories, and read nodes, logs and traces.
- `gh` for GitHub chores: read anything; create, edit, label and close issues; manage projects; review and merge PRs; check CI.
- Operate the stack: `tools/scripts/up.py`, `down.py` and `launch.py`; restart the SamDesk containers; read container logs; read Redis to check what was dispatched.

Rules:
- Every fix and every spec correction goes through a ticket dispatched with SamDesk, including small fixes found while reviewing a PR. Do not commit code directly while orchestrating. The ticket is the record of the discovery.
- Self-heal: when SamDesk itself gets in the way, follow the `samdesk-self-heal` skill. Verify, file a `samdesk-heal` issue, and keep going with a workaround. You may open a self-heal PR into `dev`, from a separate worktree. A human merges it; never merge your own self-heal PR.
- Before an action that costs money or writes outside SamDesk (launching or aborting cloud agents, merging), know why you are doing it and say so.
- Graphs with dispatchers get a Pulse on their WHEN inputs, so the graph shows how tickets arrive.
- Do not bring in other orchestration tools or services. If the job needs a tool that is not listed here, stop and tell the human. It may become a SamDesk feature once the human understands it.

</orchestrators>

<logging>

Session transcripts live under `output/logs/`. Read `output/logs/CURRENT` (JSON pointer), then that timestamp folder. One `{node}.md` per node per Supervisor generation. Opening the canvas does not rotate or move these files. See `docs/robots/ROBOTS.md` and `output/README.md`. FPS reports are `output/perf/fps.log`, not lines in the session log.

</logging>
