MegaDesk is my personal work orchestration platform. It built it as an infinitely customizable dashboard where I make custom GUIs (called nodes) to design a visual workflow for anything. 

MegaDesk is written in 3 parts: 
MegaDesk-Canvas is a python gui that contains the infinite canvas that nodes are placed onto. An instance of a canvas is called a “graph”. MegaDesk-Canvas is a unified front-end to orchestrate anything. 
MegaDesk-Supervisor is a python back-end manager that controls the lifecycles of each node’s backend. This allows node’s to have asynchronous backends that don’t lag the entire Canvas. It also stops you from losing all your work if you fat finger the close button or switch graphs. Also in-control of logs via pipes from node's procs. 

Design principles: 

Expressiveness is the priority. The dream is to take any arduous process and turn it into a little digital factory board. This means nodes are designed to be fairly source agnostic. This makes it easier to hijack existing nodes to serve new purposes and serves the “re-useability” purpose of modularity. It is, however, kind of a security vulnerability and makes dependency control a little more difficult. 

What is a node: 


A node is basically just a script. Almost anything can be a node, as long as it has these characteristics: 
Have a pyproject wrapper that contains MEGADESK metadata. This is how the Canvas discovers available nodes.
Have get_fe_spec(), get_be_spec(). Methods that are called by the Canvas or Supervisor to get setup/teardown instructions. 


Implementation of what the methods due is left to node-based implementation. 

Nodes I use:
- Git: holds a git URL and broadcasts it on a GIT source pin to every node it is cabled to
- WorkDispatcher: probes a git remote for a target label and turns issues into tickets. Pressing the tickets publishes them as CLOUDORDERs for CloudFactory
- CloudFactory: deploys a cloud agent with Cursor.
- PrManager: pull request manager to quickly validate agent's work and merge.
- AutoIntegrate: looks for merge conflicts and allows you to dispatch a cloud agent to merge them via the factory pathway

Planned nodes: 
- Ralph node: takes a local repo and sends agents to work on it until all issues are resolved. Works serially and no sandbox. Used when i'm lazy and just want to bang something out on a clean computer
- Orchestrator: takes a huge design list and breaks them down into smaller pieces, creates issues, and dispatches agents. Natural balancer node. 

Blah Blah Blah 

