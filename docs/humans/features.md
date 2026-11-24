# Current functionalities (non exhaustive): 

## Dev

| feature | implementation | status |
| --- | --- | --- |
| Having a clear style guide surrounding aesthetics | docs/policies/node-style.md | Revised and stored in node-style.md and AGENTS.md | 
| Having a library of common building blocks to enforce standardization | lives in contracts | This needs work and more human investment. I'd like to have large template-based UI elements| 
| Having an API document for every node | Exists per node | Exists and reviewed as of 11/16/2026 | 
| Having a skill that sets up new nodes | Local skills | Exists, but I'm not sure if agents invoke it. | 
| CI | Implemented by agent | I haven't personally investigated this yet
| CD | Unimplemented | This will be useful when an AWS instance hosts the project, but until that happens, this isn't necessary.|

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
| Raise a server that can receive messages over an open network | server ingress | Big feature that hasn't received proper human investment. MCP server has been smoketested locally with a smoke works. | 
| Send messages over a public network to an endpoint. | X | Doesn't exist | 
| Combine who, what, when, why into a work order | work stage | functional, but uses outdated wording currently being refined.| 
| trigger a "when" event | pulse | functional |
| Have an MCP server where every API for every node is implemented. | Server | Exists and works | 


## UX 

Description: Making it easy and appealing to use

| feature | implementation | status |
| --- | --- | --- |
| install SamDesk | install script | functional but needs better secret injection | 
| Have a desktop icon. | Tools/install desktop icon | Functional | 
| front end logs are visible from SamDesk | Engine pipes messages to supervisor pane | broken |
| back-end logs are visible from SamDesk | Supervisor pipes messages to front-end | functional, but is very unnecessarily verbose |
| Have a Lucid Chart-like way of putting stickies on a board, organizing them, and drawing connections. | Vision board | Underinvested, but is becoming more relevant | 
| Combine multiple nodes into a single package called a module. | module function | untested | 
| Save a graph with ctrl S or save button and capture paramaters | Canvas | Can be saved with a button, but Ctrl+S doesn't work. |
| Monitor FPS of the canvas. | Engine? | Hypothetically functional but has never actually been tested. | 
| Output logs to an output folder | engine | functional first pass that holds. Needs hardening in the future and trace consumption. | 

## Dev Ops 

Description: enabling optimal progress on complicated multi-step projects, facilitating clear communication, saving and managing rich context. 

| feature | implementation | status |
| --- | --- | --- |
| connect to github | git node | functional |
| pull photos from github issues onto local machine | git | unclear but probably works, considering that agents have done it before. | 
| make failed PRs into tickets that can have their merge issues resolved | Merge Resolver | functional. TARGET names the base; with no TARGET, every base |
| Take a git issue as a "what" | work dispatcher | functional | 
| The ability to run a PR's tests on a new factory. Example: we implement something in the cloud that has hardware integration, and then we test it using a remotely run cloud agent with that hardware. | X | Doesn't exist | 

## Agents

Pass context rich WORK_ORDERS to factory nodes that invoke agents to execute the WORK_ORDER. 

| feature | implementation | status |
| --- | --- | --- |
| dispatch work to a cursor cloud agent | cloud factory | functional |
| dispatch work to a local computer through the cursor cloud interface | cloud remote | functional |
| Collect agent traces, including tool calls. | implemented in the factory nodes and logged in engine as output | functional but un-utilized | 
| Ask a question to an agent about Git repo | git issue builder | The agent never actually sees the repo and has no context, so this totally broken | 
| Show PRs | PR Manager | I don't really know what this note is supposed to do. THis node will surely be removed soon|