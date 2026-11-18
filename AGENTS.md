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

<logging>

Session transcripts live under `output/logs/`. Read `output/logs/CURRENT` (JSON pointer), then that timestamp folder. One `{node}.md` per node per Supervisor generation. Opening the canvas does not rotate or move these files. See `docs/robots/ROBOTS.md` and `output/README.md`. FPS reports are `output/perf/fps.log`, not lines in the session log.

</logging>
