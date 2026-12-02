# SamDesk MCP server

`samdesk_engine.mcp` lets an agent on this computer build, wire, run, and explain the graph open on the SamDesk canvas. It is an Engine subsystem: `Engine.start_services()` starts it (through `services.start_mcp`) and `Engine.stop_services()` stops it, in the same way as the in-process Supervisor. It serves MCP Streamable HTTP at `http://127.0.0.1:8765/mcp`, built on the official `mcp` Python SDK (pinned in `source/requirements.txt`).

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

Try it: `python tools/scripts/up.py`, then `.venv/Scripts/python tools/scripts/mcp_demo.py`. The demo builds a small labelled graph named `mcp-demo`, prints its description, saves `output/mcp/demo.png`, and calls no node action.

## Threading model

- The server runs on its own thread (`samdesk-mcp`) with its own asyncio loop (uvicorn). The Engine's frame thread is never the loop.
- Each tool body runs on a worker thread (`anyio.to_thread`), not on the loop and not on the frame thread.
- Anything that touches Dear PyGui, the `GraphModel`, or the `DisplayEngine` goes through `Engine.call_on_frame(fn, *args, timeout=10.0)`. It queues `fn` and runs it at the top of the next `step()`; the result (or the exception it raised) comes back to the caller. If the frame loop does not run it within `timeout`, the caller gets `TimeoutError` and the call is skipped, never run late. Called from the frame thread, `fn` runs inline. After `stop_services()` it raises `EngineStopped`. `Workspace` uses 10 s for small calls and 60 s for hosting a node or switching a graph.
- Redis and file reads (back-end state, `supervisor_status`, logs, traces, graph files) run on the worker thread, off the frame.
- `wait` loops on the worker thread and takes a short frame snapshot of the node every 0.1 s, so the canvas keeps drawing while it waits.
- Tests enforce this. `tests/test_mcp_server.py::test_tools_touch_dear_pygui_on_the_frame_thread_only` and the flagship test wrap every `dearpygui` function with a thread assertion (`tests/mcp_harness.py::guard_frame_thread`).

## Environment variables

| Name | Default | Meaning |
| --- | --- | --- |
| `SAMDESK_MCP` | on | `0`, `false`, `no`, or `off` turns the server off. Anything else leaves it on. The Engine starts it whenever it starts the Supervisor. |
| `SAMDESK_MCP_PORT` | `8765` | TCP port. An unset or invalid value falls back to 8765; `0` lets the OS choose. |
| `SAMDESK_MCP_BIND` | `127.0.0.1` | Interface to listen on. The compose file sets `0.0.0.0` inside the container. |
| `SAMDESK_MCP_READONLY` | off | `1`, `true`, `yes`, or `on` refuses every mutating tool. Reading tools still work. |

Compose passes `SAMDESK_MCP` and `SAMDESK_MCP_READONLY` through from the host environment.

## Tools

Twenty-two tools. Names are snake_case and stable. Mutating tools are marked (changes).

- `list_catalog`: every installable node with its summary, pins, parameters, and actions.
- `get_graph`: the open graph: path, unsaved-change flag, members with live status and pins, cables.
- `describe_graph`: the graph in plain English, in flow order, ending with a "Needs attention" list.
- `add_node` (changes): add a catalog node with a required nickname; start its back-end if it has one.
- `remove_node` (changes, destructive): remove a member and its cables; its back-end stops.
- `connect` (changes): cable an output pin to an input pin of the same kind.
- `disconnect` (changes, destructive): cut one cable.
- `set_parameters` (changes): merge `{NAME: value}` into a member's graph parameters; the node is rebuilt around them.
- `rename_node` (changes): change a member's nickname.
- `list_actions`: a member's public actions with argument schemas and safety hints.
- `call_action` (changes): call one public action of a member with schema-checked arguments.
- `read_node`: what one node shows now: status, lamps, lists, buttons, inputs, parameters, back-end state, last error.
- `arrange` (changes): lay the graph out left to right by cable flow, snapped to the grid, and fit the view.
- `wait`: wait up to 120 s for a node's status text, lamp state, or back-end state, then return its snapshot.
- `screenshot`: a PNG of the `graph`, one `member`, or the whole `viewport`.
- `list_graphs`: the graph files in the graphs home and which is open.
- `open_graph` (changes): open a saved graph; refused with unsaved changes unless `discard_changes`.
- `new_graph` (changes): create and open an empty graph; same unsaved-changes rule.
- `save_graph` (changes): save the open graph, or save a copy under `name` (`overwrite` replaces an existing file).
- `get_logs`: tail of a current-session log (`canvas`, `supervisor`, `mcp`, or a back-end name).
- `get_trace`: one coding agent's trace, newest records first, capped.
- `supervisor_status`: the Supervisor's state and lock, Redis, the running back-end processes, and the graph runners (`runners`: graph, status, pid, alive, uptime, heartbeat age, member back-ends).

Resources (read-only):

- `samdesk://catalog`: the catalog as JSON.
- `samdesk://graph`: the open graph as JSON.
- `samdesk://graph/description`: the plain-English description.
- `samdesk://nodes/{name}/api` and `samdesk://nodes/{name}/readme`: a node's `API.md` and `README.md`.
- `samdesk://logs/{node}`: tail of a current-session log.

Subscribed clients get resource-updated notifications for `samdesk://graph` and `samdesk://graph/description` only. They fire when the Engine bus announces `CANVAS:GRAPH` and after any graph-changing tool. The catalog, node docs, and logs do not notify.

Prompt: `build_workflow(goal)` returns a short guide to composing, checking, and saving a graph for the goal: read, add, connect by pin kind, set parameters, arrange, describe, screenshot, save, and ask the user before an external or destructive action.

## Node actions

`call_action` exposes only the calls in each node's `API.md`. Each node declares them as data in its `*_actions.py` through `samdesk_contracts.actions`; see `source/contracts/actions.md`. An action's flags become MCP hints: `read_only` is `readOnlyHint`, `destructive` is `destructiveHint`, `external` is `openWorldHint`. `list_actions` shows them per action. The `call_action` tool itself is annotated as mutating, destructive, and open-world, because it cannot know which action will be called; read-only mode is decided per action, so a read-only action still runs.

## Safety and legibility

- Host and Origin are checked by the SDK's DNS-rebinding protection. Only `127.0.0.1`, `localhost`, and `[::1]` are answered, on any port.
- There are no tokens in v1. The only access control is that the listener is loopback (or Docker's loopback-only publish).
- A taken port is one warning line in the log. The Engine and the UI run without MCP; set `SAMDESK_MCP_PORT` to use another port.
- Read-only mode (`SAMDESK_MCP_READONLY=1`) refuses every tool that changes something, and refuses non-read-only actions in `call_action`.
- Every mutating tool narrates on `ENGINE:STATUS` as `agent: ...` with the note tone, so the person watching sees what the agent did.
- Every call, with its arguments, outcome, and time, is written to the audit log `output/logs/<session>/mcp.md`. The log uses `RedactingFormatter`; arguments, results, resource text, and error text are redacted before they leave or are logged.
- Before the first graph-changing call on a graph file in an Engine session, the file is copied to `graphs/.mcp-backup/<UTC timestamp>-<name>.json` (git-ignored). `call_action` does not trigger a backup, since it does not edit the graph file.
- No secrets and no folder-grant paths cross MCP. Parameters are plain settings; the tool text tells the agent never to put a credential or host path in one.
- Output is bounded and says when it was cut: logs (at most 2000 lines, 1 MiB read), traces (at most 500 records, 64 KiB, fields cut at 4000 characters), face lists (row and text limits), and `truncated` flags on the results.

## Files

- `__init__.py`: lazy exports; importing the package does not import the MCP SDK.
- `settings.py`: the environment switches and the loopback Host and Origin lists.
- `icon.py`: the desktop mark as the PNG data URI on `serverInfo.icons`.
- `service.py`: `McpService`: thread and loop, port binding, protocol handlers, argument validation, read-only guard, audit log, narration, resource notifications.
- `tools.py`: the 22 tool definitions (schemas, hints, handlers) plus log and trace readers.
- `workspace.py`: the server's hands on the canvas; every `_f_*` function runs on the frame thread via `call_on_frame`. Also graph files and backups.
- `face.py`: reads a hosted node's face by walking its Dear PyGui items (frame thread only).
- `describe.py`: the deterministic plain-English graph description and the "Needs attention" list.
- `arrange.py`: the pure left-to-right layout and free-slot placement.
- `prompts.py`: the `build_workflow` prompt.

## Tests

- `tests/test_mcp_icon.py`: the handshake icon is the desktop mark, as a PNG.
- `tests/test_mcp_server.py`: start, connect, loopback-only, audit log, frame-thread guard.
- `tests/test_mcp_tools.py`: every tool, resource, and the prompt through the SDK client.
- `tests/test_mcp_nodes.py`: every catalog node through `call_action`, with fakes.
- `tests/test_mcp_flagship.py`: an agent builds, explains, runs, and saves a ticket workflow, with the frame-thread guard on.
- `tests/test_mcp_demo.py`: `tools/scripts/mcp_demo.py` against a harnessed canvas.
- `tests/test_call_on_frame.py`: the semantics of `Engine.call_on_frame`.
- `tests/test_action_parity.py`: each node's declared actions equal the calls in its `API.md`.
- `tests/mcp_harness.py`: the shared SDK client and `guard_frame_thread` (not a test file).
