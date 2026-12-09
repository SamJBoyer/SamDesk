# SamDesk MCP server

`samdesk_engine.mcp` lets an agent on this computer build, wire, run, and explain SamDesk graphs. It talks to each graph's runner directly over Redis, by graph name, and waits for the reply (`source/contracts/redis/runner.md`); it does not go through the canvas. The canvas is a viewer of one graph, and only `screenshot` needs it. It is an Engine subsystem: `Engine.start_services()` starts it (through `services.start_mcp`) and `Engine.stop_services()` stops it, in the same way as the in-process Supervisor. It serves MCP Streamable HTTP at `http://127.0.0.1:8765/mcp`, built on the official `mcp` Python SDK (pinned in `source/requirements.txt`).

It is local only in v1. `source/server/` and its `/mcp` stub are untouched. Remote access would be added later by having the server container proxy `/mcp` to the Engine behind a credential.

## Connect

Claude Code, in this checkout: the repo-root `.mcp.json` registers a server named `samdesk`, so Claude Code picks it up on its own. Elsewhere:

```
claude mcp add --transport http samdesk http://127.0.0.1:8765/mcp
```

Claude Desktop: add an HTTP-capable MCP entry that points at the same URL. If your Desktop version only launches local (stdio) servers, put a generic HTTP-to-stdio bridge such as `mcp-remote` in front of the URL; check that tool's own documentation for its arguments.

```json
{
  "mcpServers": {
    "samdesk": { "type": "http", "url": "http://127.0.0.1:8765/mcp" }
  }
}
```

The Docker stack publishes the port as `127.0.0.1:8765:8765` (`source/docker-compose.yml`), so the host reaches it and nothing else does. Inside the container the server binds `0.0.0.0` (`SAMDESK_MCP_BIND`) so that publish can reach it.

The handshake advertises the desktop mark (`source/docker/samdesk.ico`, the same bytes as `tools/scripts/samdesk.ico`) as a PNG data URI on `serverInfo.icons`, so a client that draws MCP server icons can show it beside the name.

Try it: `python tools/scripts/up.py`, then `.venv/Scripts/python tools/scripts/mcp_demo.py`. The demo builds a small labelled graph named `mcp-demo` in its runner, prints its description, saves `output/mcp/demo.png` when the canvas is showing `mcp-demo` (otherwise it says so and skips the picture), and calls no node action.

## Addressing: the `graph` argument

Every graph-scoped tool takes a required `graph`: the runner's graph name, which is the graph file's stem in the graphs home (`bug-intake` for `graphs/bug-intake.json`; `list_graphs` shows them). Every result names the graph it acted on. A graph that is unknown, or whose runner is not running (no `RUNNER:HB:<graph>` heartbeat with status `running`), is refused with the list of running graphs. What the canvas is viewing never matters, except to `screenshot`. A runner owns its graph, so there is no "open graph", no unsaved-change guard and no `discard_changes`: every design edit is applied to the live graph and written to its file before the reply, and `save_graph` additionally captures parameter values that actions changed.

## Threading model

- The server runs on its own thread (`samdesk-mcp`) with its own asyncio loop (uvicorn). The Engine's frame thread is never the loop.
- Each tool body runs on a worker thread (`anyio.to_thread`), not on the loop and not on the frame thread.
- Runner requests go through `runners.RunnerClient`: `send_request` on the worker thread for the `lifecycle`, `design` and `action` families (it blocks up to the request's timeout, 5 s for a design command, 15 s for an action, 30 s for a start), and plain Redis reads of `RUNNER:STATE:<graph>`, `RUNNER:MEMBER:<graph>:<id>` and `RUNNER:HB:<graph>`. None of it touches Dear PyGui or the frame. A timeout is reported as "the outcome is unknown": read the node before repeating anything, and never repeat `call_action` blindly.
- The frame is used twice, through `Engine.call_on_frame(fn, *args, timeout=10.0)` (it queues `fn` and runs it at the top of the next `step()`; a call the frame loop does not run within `timeout` raises `TimeoutError` and is skipped, never run late; after `stop_services()` it raises `EngineStopped`): once to build the node catalog (60 s), and by `screenshot`, the one tool that reads the canvas. Past the first catalog build, no other tool uses the frame.
- `wait` loops on the worker thread and re-reads the member's published snapshot every 0.1 s.
- Tests enforce this. `tests/test_mcp_server.py::test_tools_touch_dear_pygui_on_the_frame_thread_only` and the flagship test wrap every `dearpygui` function with a thread assertion (`tests/mcp_harness.py::guard_frame_thread`); the first also counts `call_on_frame` calls and expects none from the graph tools.

## Environment variables

| Name | Default | Meaning |
| --- | --- | --- |
| `SAMDESK_MCP` | on | `0`, `false`, `no`, or `off` turns the server off. Anything else leaves it on. The Engine starts it whenever it starts the Supervisor. |
| `SAMDESK_MCP_PORT` | `8765` | TCP port. An unset or invalid value falls back to 8765; `0` lets the OS choose. |
| `SAMDESK_MCP_BIND` | `127.0.0.1` | Interface to listen on. The compose file sets `0.0.0.0` inside the container. |
| `SAMDESK_MCP_READONLY` | off | `1`, `true`, `yes`, or `on` refuses every mutating tool. Reading tools still work. |

Compose passes `SAMDESK_MCP` and `SAMDESK_MCP_READONLY` through from the host environment.

## Tools

Twenty-three tools. Names are snake_case and stable. Mutating tools are marked (changes). Every tool marked `graph` takes the required `graph` argument above.

- `list_catalog`: every installable node with its summary, pins, parameters, and actions.
- `get_graph` (graph): the runner's graph: path, status, design `rev`, members with the status line their model publishes and their pins, cables.
- `describe_graph` (graph): the graph in plain English, in flow order, ending with a "Needs attention" list (unconnected required pins, a member with an error or a failure-tone status, a back-end that is not running).
- `add_node` (graph, changes): `add_member` with a required nickname; MCP picks the `member_id` and returns it, says whether the node's model runs, and returns the effective `parameters` plus `adjusted` (below).
- `remove_node` (graph, changes, destructive): `remove_member`; its model stops and its back-ends are released.
- `connect` (graph, changes): cable an output pin to an input pin of the same kind.
- `disconnect` (graph, changes, destructive): cut one cable.
- `set_parameters` (graph, changes): merge `{NAME: value}` into a member's graph parameters; the runner applies them to the live model. The reply carries the effective `parameters` and `adjusted` (below).
- `rename_node` (graph, changes): the `rename` design op; the nickname is kept in the graph file.
- `list_actions` (graph): a member's public actions with argument schemas and safety hints.
- `call_action` (graph, changes): schema-checks the arguments against the catalog, sends `action call`, and returns the method's real return value.
- Effective parameters: a node may change a value it is given (Pulse clamps `TIMER_SEC` to 0.05..3600). The model's change is what the runner publishes and saves, so `add_node` and `set_parameters` read the member's parameters back from `RUNNER:STATE` after the design command and return them as `parameters`, with `adjusted: {NAME: {requested, effective}}` for every asked value that differs (numbers compare as numbers, so `300` against `300.0` is not an adjustment) and a sentence in the text naming them. An empty `adjusted` means the node kept everything.
- `read_node` (graph): the model's published state: status text and tone, lamps and lists derived from it, parameters, back-end state, last error, plus the raw `state` and `outputs`.
- `arrange` (graph, changes): lay the graph out left to right by cable flow, snapped to the grid: one `place` per node that moves.
- `wait` (graph): wait up to 120 s for `status_contains` (the member's published status line only), `text_contains` (anywhere in its published state), a lamp state, or back-end state, then return its snapshot.
- `screenshot` (graph): a PNG of the `graph`, one `member`, or the whole `viewport`. The one tool that needs the canvas: it works only for the graph the canvas is viewing; for any other graph it is refused with a message naming the graph on screen. MCP does not switch the canvas view.
- `list_graphs`: the graph files in the graphs home and which have a running runner.
- `open_graph` (graph, changes): `lifecycle start`: start a saved graph's runner and wait until it runs. Nothing is closed; the canvas view does not change.
- `new_graph` (graph, changes): `lifecycle start` with `create`: create an empty graph file (refused if it exists) and start it.
- `close_graph` (graph, changes, destructive): `lifecycle stop`: stop the runner and its back-ends; the file stays.
- `save_graph` (graph, changes): design `save`; with `name`, also write a copy under that name in the graphs home (`overwrite` replaces an existing file, which is backed up first). The copy is not started: it shares member ids with the original, and two running graphs cannot hold one member's back-end.
- `get_logs`: tail of a current-session log (`canvas`, `supervisor`, `mcp`, `runner-<graph>`, or a back-end name).
- `get_trace`: one coding agent's trace, newest records first, capped.
- `supervisor_status`: the Supervisor's state and lock, Redis, the running back-end processes, and the graph runners (`runners`: graph, status, pid, alive, uptime, heartbeat age, member back-ends).

A refused request reaches the model as a tool error that says what was asked, the runner's own `detail` (it names what is accepted), and what to do next. Protocol codes map to text; `timeout` says the outcome is unknown.

What a member publishes is `NodeModel.state()`, whose shape differs per node. MCP reads it generically: the status line is `state["status"]` (else `fault`, else `note`) with `state["tone"]` (boards) or a tone implied by the machine words `reachable`, `unreachable`, `checking`; lamps are the status tone and the `conn` phase (`success`, `failure`, `pending`, `warning`, `off`); lists are every state key that holds records, rows as text. The raw `state` is always in `read_node`.

Resources (read-only):

- `samdesk://catalog`: the catalog as JSON.
- `samdesk://graphs`: the graph files and which are running, as JSON.
- `samdesk://graphs/{graph}` and `samdesk://graphs/{graph}/description`: one running graph as JSON, and its plain-English description.
- `samdesk://nodes/{name}/api` and `samdesk://nodes/{name}/readme`: a node's `API.md` and `README.md`.
- `samdesk://logs/{node}`: tail of a current-session log.

Subscribed clients get resource-updated notifications for `samdesk://graphs` and, for each graph this server has touched, its `samdesk://graphs/{graph}` and `/description`. They fire after any mutating tool and when the Engine bus announces `CANVAS:GRAPH` (the canvas changed a graph). The catalog, node docs, and logs do not notify.

Prompt: `build_workflow(goal)` returns a short guide to composing, checking, and saving a graph for the goal: read, add, connect by pin kind, set parameters, arrange, describe, screenshot, save, and ask the user before an external or destructive action.

## Node actions

`call_action` exposes only the calls in each node's `API.md`; the runner serves them on the member's model (`RUNNER:ACTION`, `call`) and the method's return value comes back as the result. Each node declares them as data in its `*_actions.py` through `samdesk_contracts.actions`; see `source/contracts/actions.md`. An action's flags become MCP hints: `read_only` is `readOnlyHint`, `destructive` is `destructiveHint`, `external` is `openWorldHint`. `list_actions` shows them per action. The `call_action` tool itself is annotated as mutating, destructive, and open-world, because it cannot know which action will be called; read-only mode is decided per action, so a read-only action still runs.

## Safety and legibility

- Host and Origin are checked by the SDK's DNS-rebinding protection. Only `127.0.0.1`, `localhost`, and `[::1]` are answered, on any port.
- There are no tokens in v1. The only access control is that the listener is loopback (or Docker's loopback-only publish).
- A taken port is one warning line in the log. The Engine and the UI run without MCP; set `SAMDESK_MCP_PORT` to use another port.
- Read-only mode (`SAMDESK_MCP_READONLY=1`) refuses every tool that changes something, and refuses non-read-only actions in `call_action`.
- Every mutating tool narrates on `ENGINE:STATUS` as `agent: ...` with the note tone, so the person watching sees what the agent did.
- Every call, with its arguments, outcome, and time, is written to the audit log `output/logs/<session>/mcp.md`. The log uses `RedactingFormatter`; arguments, results, resource text, and error text are redacted before they leave or are logged.
- Before the first graph-changing call on a graph in an Engine session, its file is copied to `graphs/.mcp-backup/<UTC timestamp>-<name>.json` (git-ignored); so is a file that `save_graph(name, overwrite=true)` replaces. `call_action` does not trigger a backup, since it does not edit the graph file.
- No secrets and no folder-grant paths cross MCP. Parameters are plain settings; the tool text tells the agent never to put a credential or host path in one.
- Output is bounded and says when it was cut: logs (at most 2000 lines, 1 MiB read), traces (at most 500 records, 64 KiB, fields cut at 4000 characters), face lists (row and text limits), and `truncated` flags on the results.

## Files

- `__init__.py`: lazy exports; importing the package does not import the MCP SDK.
- `settings.py`: the environment switches and the loopback Host and Origin lists.
- `icon.py`: the desktop mark as the PNG data URI on `serverInfo.icons`.
- `service.py`: `McpService`: thread and loop, port binding, protocol handlers, argument validation, read-only guard, audit log, narration, resource notifications.
- `tools.py`: the 23 tool definitions (schemas, hints, handlers) plus log and trace readers.
- `errors.py`: `ToolError`.
- `runners.py`: `RunnerClient`: synchronous lifecycle, design and action requests to graph runners, readers of `RUNNER:STATE`, `RUNNER:MEMBER` and the heartbeats, and the protocol-error-to-text mapping.
- `workspace.py`: the server's hands on SamDesk: graphs by name through the runner client, the catalog, graph files and backups, and `screenshot` (the only canvas reader).
- `face.py`: reads a hosted node's face by walking its Dear PyGui items (frame thread only). MCP no longer uses it; the test harness does.
- `describe.py`: the deterministic plain-English graph description and the "Needs attention" list.
- `arrange.py`: the pure left-to-right layout and free-slot placement.
- `prompts.py`: the `build_workflow` prompt.

## Tests

- `tests/test_mcp_icon.py`: the handshake icon is the desktop mark, as a PNG.
- `tests/test_mcp_server.py`: start, connect, loopback-only, audit log, frame-thread guard.
- `tests/test_mcp_tools.py`: every tool, resource, and the prompt through the SDK client, against real graph runners.
- `tests/test_mcp_nodes.py`: every catalog node's pins, actions and published state through MCP.
- `tests/test_mcp_review.py`: backups, overwrite and graph-name rules.
- `tests/test_mcp_flagship.py`: an agent builds, explains, runs, and saves a ticket workflow in a Supervisor-started runner (`tests/runner_fake_gh.py` puts a canned GitHub in that process), with the frame-thread guard on.
- `tests/test_mcp_demo.py`: `tools/scripts/mcp_demo.py` against a harnessed canvas.
- `tests/test_call_on_frame.py`: the semantics of `Engine.call_on_frame`.
- `tests/test_action_parity.py`: each node's declared actions equal the calls in its `API.md`.
- `tests/mcp_harness.py`: the shared SDK client and `guard_frame_thread` (not a test file).
