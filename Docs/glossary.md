<Terms>

MegaDesk-Canvas (MDC/Canvas): This program is the central command center and workspace for a MegaDesk project. The MDC creates the canvas that displays the Node's front ends and allows you to create new graphs. The MDC is also responsible for controlling the supervisor via panel.

Nodes: Programs in MegaDesk that perform some useful action or utility. Nodes can have a front-end (FE) that can be dragged and dropped on the Canvas and/or a backend (BE) that are managed by the Supervisor. **Machine nodes** run on this computer. **Cloud nodes** run elsewhere; the canvas FE is a client.

Sub-GUI: a name for the front-end GUI part of a Node that is dropped on the Canvas.

Supervisor: Life-cycle manager that launches/terminates nodes and creates pipes between nodes used for logging.

Graph: a file that stores which nodes go onto the Canvas, their positions, and the parameters they will
start with on boot.

metrics: Worktree-root folder for session transcripts, traces, and performance reports (`metrics/CURRENT` points at the live session). One `{node}.md` per node per Supervisor generation. Canvas does not rotate these. FPS lines go to `metrics/perf/fps.log`.

Factory: a Node that deploys agents — it reads orders, builds somewhere for an agent to work, starts a harness that carries instructions in and results out, and follows the run. **CloudFactory** does that on Cursor-hosted VMs. **CloudRemote** does that with the same cloud agent, on a local machine picked from a dropdown. Both implement the `AgentFactory` surface (launch / poll / cancel). See `Nodes/CloudFactory/README.md` and `Nodes/CloudRemote/README.md`.

Run: one agent doing one order. A Factory tracks it by a **run key** (a `bc-` agent id in the cloud) and reports one of `queued`, `running`, `finished`, `error`, `cancelled`, `startup_error`.

</Terms>
