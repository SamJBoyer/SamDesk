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

Docs/ROBOTS.md is how to call current functionality. Read it. Do not edit it unless the issue you are working says to synthesize named board cards into it.
When you add a function or revise one, add a new card under `Docs/board/` using `Docs/board/README.md`. Do not edit an existing card.
A bug note or checklist that says "update `ROBOTS.md`" means "write a board card" unless that issue is a synthesis issue.
Docs/HUMANS.md is a human-oriented explaination. Read-only for agents. 
Docs/Bugs place bugs you notice here. 

AGENTS.md you're not allowed to edit this. 
README.md contains information from both ROBOTS and HUMANS. Don't edit this. 
TESTING.md contains policy on testing read this document before testing. 

Overview of code implementation: 
- SamDesk-Canvas: SamDesk-Canvas is the folder that contains the code for running the canvas that integrates the Nodes. 
- Nodes/: contains each node and its implementation. Read each node's README.md before editing. Some nodes are both Front-end and back-end. Always make sure you are placing the content in the appropriate place. Nodes may be grouped in a subfolder when they are variants of one idea — `Nodes/Demo/` is one package (`aether-demo`) with three catalog entries (pulse, chroma, stage) — but productivity nodes stay separate packages with their own entry points (`Nodes/CloudFactory`, `Nodes/CloudRemote`, `Nodes/WorkDispatcher`, `Nodes/AutoIntegrate`). Read `Nodes/CloudFactory/README.md` and `Nodes/CloudRemote/README.md` before touching the factory.
- SamDesk-Contracts: contains shared contracts between modules to ensure standardization. If a contract is modified or added make sure it is reflected in SamDesk-Contracts
- tests: contains unit tests for all implementations 
- scripts: helper scripts 
</files>

<logging>

**metrics/** is the worktree-root folder for session transcripts, traces, and performance reports. Read `metrics/CURRENT` (JSON pointer) then that timestamp folder. One `{node}.md` per node per Supervisor generation. Canvas open does not rotate or move these files — see `Docs/node_protocol.md` (Logging standard). FPS reports are `metrics/perf/fps.log`, not lines in the session log. 

</logging>
