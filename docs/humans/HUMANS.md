
SamDesk is my personal work/factory platform. It contains a canvas that you can create nodes on which can be used to create ai agents by combining nodes. The idea is to build a platform that I am 100% in control over so I can tailor any AI process to my own deterministic framework. 

Building easy and expressive nodes is the priority, so there isn't strict criteria on what a "node" can be. Generally, though, SamDesk has 3 types of expressions:
- panels: fixed panels on the left/right, top/bottom, center that contain are fixed in view 
- nodes: nodes are small guis that go on the canvas (center panel)
- cabels: connections between nodes that pass some kind of information.  



SamDesk is written in 3 parts: 

SamDesk-Canvas is a python gui that contains the infinite canvas that nodes are placed onto. An instance of a canvas is called a “graph”. SamDesk-Canvas is a unified front-end to orchestrate anything. 


SamDesk-Supervisor is a python back-end manager that controls the lifecycles of each node’s backend. This allows node’s to have asynchronous backends that don’t lag the entire Canvas. It also stops you from losing all your work if you fat finger the close button or switch graphs. Also in-control of logs via pipes from node's procs. 

Design principles: 



What is a node: 


A node is basically just a script. Almost anything can be a node, as long as it has these characteristics: 
Have a pyproject wrapper that contains SAMDESK metadata. This is how the Canvas discovers available nodes.
Have get_fe_spec(), get_be_spec(). Methods that are called by the Canvas or Supervisor to get setup/teardown instructions. 


Implementation of what the methods due is left to node-based implementation. 


