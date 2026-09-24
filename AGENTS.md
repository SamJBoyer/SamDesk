<entry-point>

This project is named "MegaDesk" 

MegaDesk uses a Dear PyGui canvas that manages modular front-end and back-end nodes to create custom agentic workflows. MegaDesk runs inside a docker container and streams UI to a web 
browser using selkies. 

</entry-point>
<files>

Obey the doc's rules: 

Docs/ROBOTS.md explains how to programatically use current functionality. Update with new functions and revisions to old functions. It is soley up to agent's discresion on how to mangage this document.
Docs/HUMANS.md is a human-oriented explaination. Read-only for agents. 
Docs/Bugs place bugs you notice here. 

AGENTS.md you're not allowed to edit this. 
README.md contains information from both ROBOTS and HUMANS. Don't edit this. 
TESTING.md contains policy on testing read this document before testing. 

Overview of code implementation: 
- MegaDesk-Canvas: MegaDesk-Canvas is the folder that contains the code for running the canvas that integrates the Nodes. 
- Nodes/: contains each node and its implementation. Read each node's README.md before editing. Some nodes are both Front-end and back-end. Always make sure you are placing the content in the appropriate place. Nodes may be grouped in a subfolder when they are variants of one idea — `Nodes/Factory/` holds CloudFactory, `Nodes/HumanGates/` holds WorkDispatcher and AutoIntegrate, `Nodes/Demo/` is one package (`aether-demo`) with three catalog entries (pulse, chroma, stage) — but productivity nodes stay separate packages with their own entry points. Read `Nodes/Factory/README.md` before touching the factory.
- MegaDesk-Contracts: contains shared contracts between modules to ensure standardization. If a contract is modified or added make sure it is reflected in MegaDesk-Contracts
- tests: contains unit tests for all implementations 
- scripts: helper scripts 
</files>

<logging>

**Logs/** is the worktree-root session transcript folder. Read `Logs/CURRENT` (JSON pointer) then that timestamp folder. One `{node}.md` per node per Supervisor generation. Canvas open does not rotate or move these files — see `Docs/node_protocol.md` (Logging standard). 

</logging>



