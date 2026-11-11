# Current functionalities (non exhaustive): 






## Dev

| feature | implementation | status |
| --- | --- | --- |
| Having a clear style guide surrounding aesthetics | STYLE.md | Exists, but I haven't read it in a while. | 
| Having a library of common building blocks to enforce standardization | unsure | I think an agent implemented it, but I don't know where. Most likely dysfunctional.| 
| Having an API document for every node | Exists per node | Exists, but I haven't read them in a long time. | 
| Having a skill that sets up new nodes | Local skills | Exists, but I'm not sure if agents invoke it. | 
| Clear testing policy | 

## Sec Ops

Description: Protecting access to potentially sensitive information.

| feature | implementation | status |
| --- | --- | --- |
| grant access to a folder on the host | folder node | i've never tried it |
| inject secrets | 1pass cli and ingress | functional | 

## Execution

Description: Making the graphs flexible and useful across diverse projects

| feature | implementation | status |
| --- | --- | --- |
| select an llm model from the cursor provider | model node | functional | 
| switch WORK_ORDERS to different factory nodes | switch node | functional | 
| Raise a server that can receive messages over an open network | server ingress | Probably functional but hasn't been tested sufficiently | 
| Send messages over a public network to an endpoint. | X | Doesn't exist | 
| Combine who, what, when, why into a work order | work stage | functional | 
| trigger a "when" event | pulse | functional |


## UX 

Description: Making it easy and appealing to use

| feature | implementation | status |
| --- | --- | --- |
| install SamDesk | install script | functional but needs better secret injection
| front end logs are visible from SamDesk | Engine pipes messages to supervisor pane | broken | *
| back-end logs are visible from SamDesk | Supervisor pipes messages to front-end | functional | *
| Have a Lucid Chart-like way of putting stickies on a board, organizing them, and drawing connections. | Vision board | dysfunctional | 
| Combine multiple nodes into a single package called a module. | module function | untested | 
| Save a graph with ctrl S or save button and capture paramaters | Canvas | Can be saved with a button, but Ctrl+S doesn't work. |
| Monitor FPS of the canvas. | Engine? | functional | 
| Output logs to an output folder | engine | functional | 

## Dev Ops 

Description: enabling optimal progress on complicated multi-step projects, facilitating clear communication, saving and managing rich context. 

| feature | implementation | status |
| --- | --- | --- |
| connect to github | git node | functional |
| pull photos from github issues onto local machine | git | unclear but probably works, considering that agents have done it before. | 
| make failed PRs into tickets that can have their merge issues resolved | auto merge | functional |
| Take a git issue as a "what" | work dispatcher | functional | 
| The ability to run a PR's tests on a new factory | X | Doesn't exist | 

## Agents

Pass context rich WORK_ORDERS to factory nodes that invoke agents to execute the WORK_ORDER. 

| feature | implementation | status |
| --- | --- | --- |
| dispatch work to a cursor cloud agent | cloud factory | functional |
| dispatch work to a local computer through the cursor cloud interface | cloud remote | functional |
| Collect agent traces, including tool calls. | implemented in the factory nodes and logged in engine as output | functional but underutilized | 
| Ask a question to an agent about Git repo | git issue builder | The agent never actually sees the repo and has no context | 
| Show PRs | PR Manager | I don't really know what this note is supposed to do. |


# Cables (work in progress)

Cables are edges between nodes. Cabes that originate from a node are "sourced" from that node and cables that terminate at a node are "sinked" to that node. Cables are used to specify the relationship between nodes and create quick flexible graphs. 

Cables send json serializeable messages structured as python dictionaries. When 2 front-end processes talk to eachother they use a message bus implemented at the ENGINE_LEVEL that sends updates each tic. 

Cables that talk to the backend will use redis pub/sub. 


Current cables (read `interrogative model`)

| Cable | Description |
| --- | --- |
| Who | Sends a string with model and parameters |
| What | Sends the target repo | 
| When | Pulse |
| Where | not actually a cable, is a node | 
| Git | Git | 


# Secrets 

SamDesk using the 1pass secret manager. We expect a vault that contains our secrets. 

python secret-store.py store-token to store the vault token securely on the os keyring 

use python secret-store.py check to check that each expected token from the vault is recieved. 

## The interrogative model (5is)

In order for a coding agent to work most effectively, it needs appropriate context. We can structure the context using the these 5 interoggotives: who, what, when, where why. This is known shorthand as the 5is "five - 'i's".

- **Who** is the model, including parameters such as `effort=xhigh`.
- **What** is the git repo. 
- **Where** are the files being changed? Which computer is implementing the work? 
- **When** should the agent start? 
- **Why** is the request: what does the user wants? Include pictures for context. 

Some nodes may source or sink multiple interogatives combined on 1 cable. For example, a node might take tickets from a git repo and dispatch towards a factory. In this example, the node may produce a combination of "what, why, and when". We call these combinations "whatwhywhen" cables. The combination "who, what, when, why" is known as a WORK_ORDER. A WORK_ORDER is dispatched towards FACTORY_NODES, which intrsinicly answer the "where" question, completing the 5is. 

## FACTORY_NODES

FACTORY_NODES are special nodes that send work to a coding agent vendor and records the traces. FACTORY_NODES are usually organized based on **where** the work is taking place. For example, the cloud factory node sends work to a cursor cloud agent which does work on a cursor-hosted computer. The Cloud remote node dispatches work to a cloud agent running on a self-hosted local computer. In both cases, the FACTORY_NODE's idenity answers **where** the work is taking place. Because of this, a WORK_ORDER leaves out the **where** and is passed to a FACTORY_NODE. 

FACTORY_NODES are also responsible for making full agent traces accessible, including tool calls and their outcomes. This facilitates observibility. Currently, this is done by sending traces to a stream in redis. 

## Tickets

A **ticket** is a GitHub issue. Tickets are often used to describe the **what** interrogative. 

--> add how images are handled, how tickets are pushed to github and pulled from github 

## Runs 

A single agent run is structured around github version control and generally consisters of this pattern: 

1. A ticket is marked as ready on github
2. SamDesk nodes create a WORK_ORDER using the ticket 
3. The WORK_ORDER is sent to a FACTORY_NODE
4. A coding agent implements the work
5. The finished coding agent pushes their work to github. 

This run cycle isn't very strict, and different stages can target different sources of information and work/tickets can be marked in diverse ways. For example, sometimes the ticket might be sourced from a git issue or a PR. 

Despite this, the pattern of starting and ending in github and having a FACTORY_NODE manage implementation is consistent. 

# logging:

![Traces](../.cache/agent-traces-flow.png)

We factories take traces and output them to redis for easy consumption from other nodes. 

## Secrets and folder grants

SamDesk uses 1password and op cli for secret management. SamDesk expects a vault with secrets which it will inject during launch. In order to use SamDesk, you have to use the secret_store script before launch to safely enter your token. This can also be used to grand folder access to SamDesk from your local computer. 

A folder grant is a short name for a directory on this computer. Graphs and the FOLDER cable carry the name. `resolve_folder` and `connected_folder` turn that name into a path where the code runs, and refuse a path that climbs out of the grant. The policy is `docs/humans/secrets.md`.

## SamDesk Engine

We build SamDesk on the underlying SamDesk Engine which handles common functions:

- Laying out and drawing the panels
- Running the frame tick
- Delivering field maps between panels and front-ends in the same process
- Appending each agent's trace and log from Redis into `metrics/Traces`

It starts the Supervisor, so a node's back-end is its own process and stays up when you switch graphs. SamDesk-Canvas hands it the panels.

## Supervisor 

Subproccesses are naitively handled by SamDesk. This allows nodes with a Python frontend to have non-python backends connected through Redis. The lifecycle of these processes are managed by the Supervisor, which is a standalone python processess launched by the Engine. The superivsor endures even when the engine is down, ensuring work stays active in case of crash / graph switch. 

## Layout 

SamDesk hosts 5 panels, left, right, center, top, and bottom. Each panel is self-contained and is managed by the SamDesk-Engine. This is important because it gives us language to distinguish the level that different features are implemented on. Below is a screenshot of SamDesk 

![SamDesk Example](../.cache/samdesk_example.png)

Below is an image of SamDesk where each panel is explicitly labelled. 

![Layout Example](../.cache/layout_example.png)

 At the lowest level, features are implemented at the ENGINE_LEVEL inside the engine. Higher up there is the PANEL_LEVEL, where the feature is implemented inside of the panel. Inside the canvas, there is the CANVAS_LEVEL, which contains the front ends of nodes. Finally, there is the SUPERVISOR_LEVEL level, where independent processes are managed by the supervisor process.

## Irreducible complexity

SamDesk's first job is to create graphs for agentic processes that have irreducible levels of complexity. Irreducible complexities are necessary complications that can't be removed through increased intelligence. For example, no matter how smart the coding agent, it will always need to access to a version control language to competently work in a codebase shared by other agents. Therefore, developing a good framework to manage this will always return value regardless of advancements in AI.
 
Current priorities are: 

- version control: As we build a system that accurately captures all of the different facets of a project in one uniform system as it changes through time. 
- intent control: How do we build a durable log of user intent? How do we use this log to extract insights into the nature of the project?
- observability: What problems do agents encounter in the field? How effective are they at doing their job? What tools do they use? What permissions do they use? Are they following policy?
- performance analytics: Can harder problems be solved? Can easier problems be done cheaper. 
- abstraction control: How do we simplify complicated problems in ways that provide shared language for both agents and humans.

# ports and sockets 

We use microservices to offload work while SamDesk stays the control room. Many of these services work over sockets to allow a flexible distriubted system where information is easily moved/stored. Here are some services SamDesk hosts.  

| Service | Purpose | Exposure |
| --- | --- | --- | 
| Redis | Message bus and short-term cache | Private loopback | 
| Selkies | Read the canvas, encode, and send to a browser | Private loopback |
| Ngrok tunnel | Expose public endpoint to send/recieve messages | Exposed |

# streaming

SamDesk was designed to be controlled via a browser. Internally, SamDesk renders a canvas using PyGUI. This canvas is something something selkies to a web browser. This allows the user to control SamDesk from a browser on a host computer while any agent running inside SamDesk runs on a seperate computer/container. 
