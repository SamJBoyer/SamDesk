## Purpose

This is a flexible visual graph engine. You should be able to build any node and connect it in a graph using many different types of edges. 
A DPG GUI that can run natively on Windows or can be accessed via Selkies on a web browser when run in containerized model 

Expressiveness is the priority. The dream is to take any arduous process and turn it into a little digital factory board. This means nodes are designed to be fairly source agnostic. This makes it easier to hijack existing nodes to serve new purposes and serves the “re-useability” purpose of modularity. It is, however, kind of a security vulnerability and makes dependency control a little more difficult. 

## Platform and architecture.

This project is going to be run on a Dear PyGUI. Want to combine the modularity and flexibility of Python with a frame and refresh-based graphics engine that is high-performance enough to allow complex visuals. 

MegaDesk is written in 2 parts: 

MegaDesk-Canvas is a python gui that contains the infinite canvas that nodes are placed onto. An instance of a canvas is called a “graph”. MegaDesk-Canvas is a unified front-end to orchestrate anything. Includes panels for non-graph-based control 

MegaDesk-Supervisor is a python back-end manager that controls the lifecycles of each node’s backend. This allows node’s to have asynchronous backends that don’t lag the entire Canvas. It also stops you from losing all your work if you fat finger the close button or switch graphs. Also in-control of logs via pipes from node's procs. 


## Distribution 

Natively, we are going to support two distributions: a Windows version and a Docker container version. I truthfully don't really have the DevOps experience to figure out how this split should be made. I understand that, conceptually, the same Python script can run basically unmodified in both, but there is going to be a significant build change chain variation in order to get it to run in two fundamentally separate environments. What I do know is that when we run in a containerized environment, we want to use Selks to connect to a web browser. This is already implemented inside of MegaDesk in the new nodes. 

We will need an MSI installer for both.

## Layout

The central object is an infinitely scrolling canvas. The left, right, bottom, and top have Collapsible panels with special information. The canvas allows you to design any graph that you want. Panels give you control. 

Planned Pannels: 
- Catalog 
- Supervisor
- Auditor 
- File control 

## Sub-node standards

We want this to be an amazing UX experience, so we need to make sure that every single subnode has a very clear structure for how it's supposed to look.
1. Scaling is implemented on the canvas level inside of the project. All subnodes are supposed to be proportionately scaled. Resizing is kept to a minimum.
2. Nodes should be inspired by pretty classic node-based coding designs. 
3. Connections are going to be a major part of the design with edges.

Have get_fe_spec(), get_be_spec(), get_tool_spec(). Methods that are called by the Canvas or Supervisor to get setup/teardown instructions. 





