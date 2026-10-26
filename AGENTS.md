# Root strategy

This project uses the following structure at the root of the project. Use this as a guide to place new files: 

root/
- docs/: all documentation goes in here. 
- output/: contains the output from source
- source/: contains all source code.
- tools/: tools for users and agents to use while developing. If tools was deleted, nothing about the behaviour of source should change.
- tests/: all tests go in here. 

Standards: 
- files that beging with a dot (.) can stay in root. This includes .gitignore, .vscode, .cursor, and other folders and files typically stored in a project's root that shouldn't go into our subfolders. README.md and AGENTS.md can go in the root.
- code necessary for the project's functionality MUST belong in source. If everything else but source was deleted, the project should still be runnable. 
- tools must not contain code that the user needs to run the project. Tools exclusivly contains internal development tools useful for working on the project .
- if tests were deleted, the project should still run with no differences in behaviour 
- output includes all data harvested/produced from the project during runtime, including logs, performance stats, data, etc. 
- Don't be dogmatic. Using this organizational strategy doesn't forbid the existance of other folders in root, and different projects will have different needs for root level folders 
- If the project has any reason to not use this, or if it fights the conventional setup, you have permission to ignore it.

# DOCSTRUCT

This project follows DOCSTRUCT, a convention shared by agents and human operators so they can communicate clearly.

## `docs/robots/ROBOTS.md`

`ROBOTS.md` is a curated list of the functions, objects, and notes in this repo. Agents read it to understand the codebase. Because humans don't need to read it, this document can be very verbose and specific. 

Never merge board items into `ROBOTS.md` unless you are specifically asked. Board messages are merged into `ROBOTS.md` automatically.

## `docs/robots/board/`

When you finish a task, write a Markdown file in `docs/robots/board/`. Explain the issue you worked on, the change you made, and anything else a future agent needs to know. Always write a new board entry before wrapping up. 

## `docs/humans/HUMANS.md`

`HUMANS.md` is a curated subset of `ROBOTS.md`. It contains the tasks, functions, and other notes a human operator needs in order to understand the repo quickly.

Never modify `HUMANS.md`. This document is for humans only.

## `docs/humans/ABSTRACTIONS.md`

`ABSTRACTIONS.md` is the most important documentation file. It describes the abstractions implemented in this repo.

Keep those abstractions well documented, accurate, and easy to understand. They keep the user oriented in the repo while changes happen quickly. Never edit ABSTRACTIONS.md unless specifically asked by a human. If agents freely contribute to human-centric documents, they inevitably get overwhelmed with uncurated text that leads to documentatin fatigue. 

## `docs/ontology/`

`docs/ontology/` contains an RDF file in OWL. It states the ontology the user wants agents to use.

Never edit the ontology unless specifically asked by a human operator. Treat it as the source of truth. A term the user writes as `UPPERCASE_LOWERCASE` is a defined term in that ontology.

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
