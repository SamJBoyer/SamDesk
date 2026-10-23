# SamDesk node protocol

Canonical reference for how Nodes are discovered, launched, hosted on the canvas, and torn down. Glossary: [`Docs/glossary.md`](glossary.md). Redis Supervisor streams: [`SamDesk-Contracts/redis/supervisor.md`](../SamDesk-Contracts/redis/supervisor.md). Canvas-package layout and DPG chrome: [`SamDesk-Canvas/docs/canvas.md`](../SamDesk-Canvas/docs/canvas.md).

A **node** is a modular tool inside SamDesk. Nodes can expose a front-end (FE), a back-end (BE), or both. Discovery reads each node's `pyproject.toml` entry-point table as a manifest and imports that module from the worktree. An installed `SamDesk.nodes` entry point is only a fallback for a package that is not in the tree.

Nodes come in two kinds:

| Kind | Where the process runs | Catalog | Supervisor |
|------|------------------------|---------|------------|
| **Machine** | This computer. `BeSpec.argv` is a local subprocess. | Machine section | `LAUNCHREQUEST` when `FeSpec.backends` is set |
| **Cloud** | Elsewhere (HTTP). The canvas FE is a client. | Cloud section | No local BE (`get_be_spec()` is `None`, empty `backends`) |

`FeSpec.kind` is `"machine"` (default) or `"cloud"`. All current nodes are machine nodes (a local FE, and a local BE when `FeSpec.backends` is set).

| Half | What it is | Who uses it |
|------|------------|-------------|
| **FE** | Always Dear PyGui. Integrated into the SamDesk canvas shell. | SamDesk canvas (`SamDesk-Canvas/`) via `get_fe_spec()` → `FeSpec` |
| **BE** | Long-lived process (argv + optional cwd). Managed as a subprocess. | Canvas-owned Supervisor BE via `get_be_spec()` → `BeSpec` |

Shared contract lives in the installable `samdesk-contracts` package (`SamDesk-Contracts/`): `FeSpec`, `BeSpec`, entry-point discovery, `SupervisorClient`, `frame_pump`, the engine panel protocol (`panel`), local pub/sub (`pubsub`), and logging helpers.

The program's base is the **SamDesk Engine** (`SamDesk-Engine/samdesk_engine/`): it owns the Dear PyGui context, the frame loop, Supervisor start-up, and a five-slot dock of panels (file explorer top, catalog left, canvas center, Supervisor right, status bottom). FEs are hosted on the canvas panel's board. Everything in the engine's process can talk over `samdesk_contracts.pubsub` (Redis-shaped, in-memory, delivered on the UI thread each frame); FE ↔ BE traffic stays on Redis. See `Docs/ROBOTS.md` (SamDesk Engine).

**Supervisor** is Canvas infrastructure (`SamDesk-Canvas/supervisor/`), not a Catalog / `SamDesk.nodes` entry. The BE starts on canvas launch via `samdesk_contracts.ensure_supervisor_running()` (`python -m supervisor`), called from `Engine.start_services()`. The operator UI is the engine's right panel (`supervisor.panel.SupervisorPanel`), collapsible with Nodes and Logs tabs, matching the left Catalog — not a droppable FE.

---

## Project layout convention

Each productivity node is its own installable Python project under `Nodes/<Name>/`:

```text
Nodes/<Name>/
  pyproject.toml          # REQUIRED — registers SamDesk.nodes
  <name>_node.py          # REQUIRED — get_fe_spec() / get_be_spec()
  parameters.yaml         # optional — declared graph parameter names
  secrets.yaml            # optional — declared secret names (docs/humans/secrets.md)
  …                       # app / package code for FE and/or BE
  Etc/Artwork/…           # optional icon for the Catalog palette
```

**Rules:**

1. Nodes **must** ship a `pyproject.toml` with a `[project.entry-points."SamDesk.nodes"]` entry. That table is the manifest. It does not have to be installed.
2. The canvas and Supervisor import the node directory by putting it on `sys.path` / `PYTHONPATH` (`apply_import_path`). A node with no manifest row is invisible.
3. Depend on `samdesk-contracts` so the node can import `FeSpec` / `BeSpec`. Shared runtime dependencies live in the repo `requirements.txt` (the image venv and the host `.venv`). A dependency that is not in that file has to be added there before the image or the venv can import the node.
4. FE-only, BE-only, and FE+BE combinations are all valid. Return `None` (or omit the function) for a mode you do not support. `get_tool_spec()` is optional; `discover_tools()` collects whatever it returns.
5. `get_fe_spec` / `get_be_spec` must return a ready-to-use description — the caller should not need extra setup beyond the node directory being on the import path.

---

## Entry point registration

```toml
[project.entry-points."SamDesk.nodes"]
my_tool = "my_tool_node"
```

- The **entry-point name** (`my_tool`) is the package’s discovery key.
- Prefer making `FeSpec.name` / `BeSpec.name` match that key so FE drop and BE `LAUNCHREQUEST` use the same nickname.
- The value is the node module. Discovery loads it and calls `get_fe_spec()` / `get_be_spec()` / `get_tool_spec()` when present. One manifest row serves every spec.

Examples in-repo:

| Node | Entry point | Modes |
|------|-------------|-------|
| CloudFactory (`Nodes/CloudFactory`) | `cloud_factory` | FE + BE |
| CloudRemote (`Nodes/CloudRemote`) | `cloud_remote` | FE + BE |
| PRManager | `pr_manager` | FE only |
| WorkDispatcher (`Nodes/WorkDispatcher`) | `work_dispatcher` | FE only |
| AutoIntegrate (`Nodes/AutoIntegrate`) | `auto_integrate` | FE only |
| Git (`Nodes/Git`) | `git` | FE only, GIT source |
| GitIssueBuilder (`Nodes/GitIssueBuilder`) | `git_issue_builder` | FE only, GIT sink, chat that files an issue |
| Pulse (`Nodes/Pulse`) | `pulse` | FE only, WILDCARD timer / tap |
| Model (`Nodes/Model`) | `model` | FE only, MODEL source |
| WorkStage (`Nodes/WorkStage`) | `work_stage` | FE only, joins who / whatwhy / when |
| Git Webhook (`Nodes/GitWebhook`) | `git_webhook` | FE only, JSON source for a signed pull_request delivery |
| Oscillator / Chroma / Stage (`Nodes/Demo`) | `oscillator`, `chroma`, `stage` | FE only, native-graph demos |
| Agent / Squad (`Nodes/Agent`) | `agent`, `squad` | FE only, WILDCARD wake / done |

Each package is a direct child of `Nodes/`, with its own `pyproject.toml`. One package may publish more than one entry point — `Nodes/Demo` publishes `oscillator`, `chroma`, and `stage`; `Nodes/Agent` publishes `agent` and `squad`. Each entry point is its own identity on the canvas.

---

## Required methods: `get_fe_spec()` / `get_be_spec()`

Every node module pointed at by the entry point exports:

```python
def get_fe_spec(parameters: Mapping[str, str] | None = None) -> FeSpec | None:
    ...

def get_be_spec() -> BeSpec | None:
    ...
```

Nodes that do not take parameters may keep a zero-argument `get_fe_spec()`; the caller only passes `parameters=` when the function accepts it.

`parameters` are the string kvps a **graph** saved for this member (see *Graph parameters* below). `get_fe_spec` folds them into the returned spec — `build` closes over them, `backend_parameters` is the subset (or rewrite) to drop onto `SUPERVISOR:LAUNCHREQUEST`. The host still calls `build(parent, *, tag_prefix, width, height)` with no parameters kwarg.

### `FeSpec`

Front-end description for SamDesk graph hosting:

| Field | Type | Role |
|-------|------|------|
| `name` | `str` | Node nickname (palette / graph / Redis launch) |
| `description` | `str` | Short blurb for Catalog |
| `icon` | `str \| None` | Path to an icon image, or `None`. Empty or invalid paths get a generated Catalog mark for that node name |
| `default_width` | `int` | Initial window width |
| `default_height` | `int` | Initial window height |
| `build` | callable | Builds the Dear PyGui UI into the host content parent |
| `backends` | `tuple[str, ...]` | Supervisor `node_endpoint` names to `XADD` on `SUPERVISOR:LAUNCHREQUEST` when this FE is hosted (drop **or** graph open). Empty = no BE. |
| `parameters` | `tuple[str, ...]` | Names this node recognizes, usually from its `parameters.yaml`. Empty = none. |
| `backend_parameters` | `Mapping[str, str]` | Packet dropped onto `SUPERVISOR:LAUNCHREQUEST` `parameters` (subset or rewrite of the graph values). Empty = `""` on the wire. |
| `read_parameters` | `callable \| None` | `(tag_prefix) -> mapping` so the graph bar can Capture live sub-GUI values |
| `kind` | `str` | `"machine"` (default) or `"cloud"`. Catalog groups by this. |
| `native_graph` | `bool` | `True` = FE builds pin attributes onto the hosted `dpg.node` (no scrolling content window). Demo nodes and compact pin-bearing FEs (Pulse, Git). Default `False`. |

`build` signature:

```python
def build_ui(parent: str, *, tag_prefix: str, width: int, height: int) -> None:
    ...
```

**Contract:** fill the host content parent only — no `dpg.window`, no standalone viewport. SamDesk owns the host `dpg.node` (label, position). Store a cleanup callable on the content parent with `dpg.set_item_user_data(parent, close_fn)` so the host can shut the FE down when deleting the member (the host may wrap that callable).

FEs that need a per-frame drain should use `samdesk_contracts.frame_pump.register` / `unregister`. The pump is a single module-global shared by every node on the board, so its state outlives any one FE — and outlives the DPG context. The SamDesk Engine claims it at boot and ticks it once per frame (`Engine.step()`), and resets it in `Engine.shutdown()`. Without an engine (node previews) the pump arms itself on DPG frame callbacks, and whoever owns that context calls `frame_pump.reset()` on teardown. Integration tests drive the same pump: see [`Docs/integration_testing.md`](integration_testing.md).

FE-only example pattern:

```python
from samdesk_contracts import FeSpec

def get_fe_spec():
    return FeSpec(
        name="pr_manager",
        description="…",
        icon=icon_path_or_none,
        default_width=960,
        default_height=600,
        build=build_ui,
    )

def get_be_spec():
    return None
```

### `BeSpec`

Back-end launch instruction for the Canvas-owned Supervisor:

| Field | Type | Role |
|-------|------|------|
| `name` | `str` | Managed nickname (`LAUNCHREQUEST` `node_endpoint`) |
| `argv` | `list[str]` | Full process argv |
| `cwd` | `str \| None` | Working directory (defaults to `None`; often the node package root) |
| `secrets` | `tuple[str, ...]` | Secret names this process may see, usually `load_secret_names(__file__)` from its `secrets.yaml`. Empty = none. |

Launch contract (Supervisor owns capture):

```text
subprocess.Popen(
  BeSpec.argv,
  cwd=BeSpec.cwd,
  stdout=log_file,          # metrics/{session}/{name}.md
  stderr=STDOUT,
  env={…, PYTHONPATH, SAMDESK_UNIQUE_ID, SAMDESK_NODE, SAMDESK_LOG_PATH, SAMDESK_PARAMETERS},
)
```

`env` is the Supervisor's environment passed through `scoped_env`. The only
secrets in it are the ones `BeSpec.secrets` names; see
[`secrets.md`](secrets.md).

BE processes should write diagnostics to stdout/stderr (or call
`samdesk_contracts.configure_node_logging()` at startup) and wrap `main` in
`NodeRuntime.from_env(...)` so they heartbeat their real `os.getpid()` every 5s
and exit when `NODE:SHUTDOWN` is `1` or Redis is unreachable. Supervisor merges
both streams into one `{node}.md` per node under the worktree `metrics/{session}/`
(see *Logging standard* below), not the worktree that last installed contracts.

BE-only example pattern:

```python
from samdesk_contracts import BeSpec

def get_be_spec():
    return BeSpec(
        name="cloud_factory",
        argv=[sys.executable, "-u", "-m", "CloudFactoryManager"],
        cwd=str(package_root),
    )

def get_fe_spec():
    return None
```

FE+BE example: `get_fe_spec()` returns an `FeSpec` with `backends=(name,)`; `get_be_spec()` returns the `BeSpec` (see `Nodes/CloudFactory/cloud_factory_node.py`).

## Discovery API (`samdesk_contracts`)

`iter_node_manifests()` walks `Nodes/**/pyproject.toml` (override the root with `SAMDESK_NODES_ROOT`) and reads group `SamDesk.nodes` with `tomllib`. `apply_import_path()` puts those directories, `SamDesk-Contracts/`, and `SamDesk-Canvas/` at the front of `sys.path` and `PYTHONPATH`. Installed entry points in the same group are consulted only for names the tree does not already declare. A tree row wins on a name clash.

| Function | Returns |
|----------|---------|
| `iter_node_manifests()` | `(entry name, module, node directory)` for every manifest row |
| `nodes_root()` | Directory scanned for manifests (`SAMDESK_NODES_ROOT` or `<worktree>/Nodes`) |
| `apply_import_path()` | `PYTHONPATH` value after prepending discovered roots |
| `discover_frontends()` | `dict[str, FeSpec]` — every node that returns an `FeSpec` |
| `discover_backends()` | `dict[str, BeSpec]` — every node that returns a `BeSpec` |
| `discover_tools()` | `dict[str, tool spec]` — every node whose `get_tool_spec()` returns a value |
| `load_fe_spec(name, parameters=None)` | One FE spec, rebuilt with graph parameters when given |
| `load_be_spec(name)` | One BE spec (matches manifest name or `BeSpec.name`) |
| `get_backend(name)` | `BeSpec \| None` by nickname (also resolves via discovery keys / `BeSpec.name`) |

Keys prefer `spec.name`, falling back to the manifest name. Top-level module names must stay unique across node directories because they share one `sys.path`.

Related public helpers (same package): `SupervisorClient`, `ensure_supervisor_running`, `configure_node_logging`, `frame_pump`, `resolve_redis_url`, `redis_connect`. Redis connection constants: `DEFAULT_REDIS_URL`, `SUPERVISOR_SINGLETON_KEY`, `SUPERVISOR_ALIVE_KEY`. All Redis clients honor **`REDIS_URL`**. Auto-provisioned Docker Redis (and Redis Insight, if `SAMDESK_REDIS_INSIGHT=1`) bind **loopback only** (`127.0.0.1`), not `0.0.0.0`. See [`SamDesk-Contracts/redis/README.md`](../SamDesk-Contracts/redis/README.md).

---

## How the FE uses nodes (SamDesk graph)

1. On startup, SamDesk-Canvas calls `ensure_supervisor_running()` so the Supervisor BE (`python -m supervisor`) is up before UI drop can request BE launches. Then it calls `discover_frontends()` (via `engine.samdesk_registry.discover_samdesk_frontends`) and fills the Catalog palette (`samdesk:<name>`). Icons come from `FeSpec.icon`, with a generated mark when that path is empty or invalid. A **graph bar** (the engine's top panel, `panels/file_explorer.py`) sits above the Catalog so the operator can pick, save, save-as, Capture, or delete a graph; its messages appear on the bottom status strip (`ENGINE:STATUS`). The Supervisor operator UI is the engine's right panel (Nodes / Logs tabs, `SupervisorPanel`) — it is not a Catalog entry. Selecting a hosted node on the board publishes `CANVAS:SELECTED`, and the Supervisor panel shows that node's session log in the Logs tab, wrapped to the pane (newest 200 lines, each line in full, scrolled to the newest). Dear PyGui highlights the running list's first row on its own; that highlight is not a selection, so it does not replace the open log and Stop does not kill that process until the operator clicks the row. When the selected process leaves the running list, the Logs tab stays on that node's session log.
2. Dropping a node places a graph member (`type: "samdesk"`, `node_name` in the open `.json`) and hosts the FE as a native `dpg.node` inside the graph `node_editor` via `FeSpec.build`. Graph parameters for that member are passed into `get_fe_spec(parameters=…)`.
3. Nodes on the board are always the live FE (no placard / closed state). Middle-mouse pans the editor; the wheel zooms the graph (theme, node fonts, widget sizes) around the pointer only while the cursor is on empty canvas. Over a node, a side pane, or the open graph list the wheel scrolls that content instead of the graph. Member `position` is a zoom-independent world point; the canvas maps it through zoom + pan and pixel-snaps edges so repeated scale cannot drift bounds into each other. The editor grid coarsens as you zoom out. Demo FEs expose typed pins (signal / color / gate); WorkDispatcher and AutoIntegrate expose WORK; Git exposes a GIT source that carries a repo URL; Pulse exposes WILDCARD pins that fire a bound API method on emit; Agent and Squad expose WILDCARD pins — an incoming pulse calls WAKE, and the node emits when its (faked) run finishes. Mismatched cables are refused. Delete removes selected cables, then selected node(s).
4. After drop **and** when a saved graph is opened, the host reads `FeSpec.backends` and `XADD`s one `SUPERVISOR:LAUNCHREQUEST` per endpoint with `parameters` set to `FeSpec.backend_parameters` (skipped if that BE is already alive, Redis is down, or Supervisor is not up). The supervisor also refuses a second process of the same BE type when a request does arrive.

Any `.json` file can be opened as a graph. Files that are not a graph (`members` missing, invalid JSON, unknown member `type`, malformed `connections`) raise `GraphError`; the graph bar puts the message on the status strip and leaves the open graph untouched.

Canvas-side install (also summarized in `SamDesk-Canvas/readme.md`):

```bash
python scripts/up.py   # operator Canvas + Redis + Selkies; Supervisor starts with the canvas
```

The image installs `requirements.txt` into `/opt/samdesk`. Compose bind-mounts
the worktree at `/workspace`, and discovery imports nodes from that mount.
Rebuild the image when `requirements.txt` or the base image changes. A new
node folder does not need a rebuild; restart the canvas so the catalog scans
again. Host pytest uses a repo `.venv` built from that same requirements file.

### Hosted shell (`SamDeskMember`)

FEs are hosted inside native Dear PyGui `dpg.node` items in a `dpg.node_editor` (not floating `child_window` shells over a drawlist). The FE fills a host content parent via `FeSpec.build`.

| Owner | Responsibility |
| --- | --- |
| **Canvas** | `dpg.node` + caption, content parent **or** native pin attributes, editor-grid position, typed cables, wheel zoom, delete |
| **FE `build()`** | Widgets inside the host content parent only — no `dpg.window`, no standalone viewport |

Delete (or Backspace, when a text field is not focused) removes the selected members from the board and from the open graph file.

### Graph parameters

A node that takes parameters ships `parameters.yaml` next to its entry-point module: a flat list of recognized names (`#` starts a comment). Example (`Nodes/WorkDispatcher/parameters.yaml`):

```yaml
- ISSUE_LABEL # the issue label this gate tracks (default agent-ready)
- MAX_DEPTH # rows shown before the list scrolls; same default (2) and limit (20) as Merge Manager
```

Helpers live in `samdesk_contracts.parameters` (`load_parameter_names`, `normalize_parameters`, `parameters_to_json`, `parameters_from_env`). The graph stores a value per declared name per member. **Capture** on the graph bar reads live sub-GUI values via `FeSpec.read_parameters` and writes them into the graph. What a node does with incoming parameters is its own business, but a parameter never holds a secret or a host path: graphs are shared and move between computers. Credentials go in `secrets.yaml`, and folders are named by grant ([`secrets.md`](secrets.md)). A Git node stores `GIT_URL` and broadcasts it on a GIT source pin. WorkDispatcher, AutoIntegrate, and PRManager read that URL from their GIT sink and do not keep a URL field.

**Capture** also writes the live typed cables into the graph's top-level `connections` list. Save / Save As / canvas shutdown snapshot the same list so a reopened graph reseats those cables after the members host.

A Supervisor-launched BE reads the same packet from `SAMDESK_PARAMETERS` (JSON object, or empty).

### Graph member persistence

Members and cables are serialized into a graph `.json` (default `Graphs/default.json`; the bar can point at any file). Boot prefers the last open path in `Graphs/CURRENT` when that file still points at a valid graph. Persistence is `{"members": {...}, "connections": [...]}`. Older files without `connections` still load. Discriminator in JSON is **`type: "samdesk"`**.

| Field | Role |
| --- | --- |
| `member_id` | Instance GUID |
| `type` | Always `"samdesk"` |
| `nickname` | Display name (from `FeSpec.name`) |
| `node_name` | Discovery / FeSpec name |
| `position` | World-grid `(x, y)` (zoom-independent; canvas pixel-snaps the display mapping) |
| `parameters` | String kvps for names declared in the node's `parameters.yaml` |
| `data` | FE payload: `width`, `height`, `node_name`, … |

`icon` lives on `FeSpec`, not on the member record. A missing file is drawn as that node's generated mark.

`connections` is a list of typed cables. Each entry names both pin ends by member id + pin `name` + `role`, plus the cable `kind` (`git`, `work`, `why`, `where`, `model`, `signal`, `color`, `gate`, `folder`, `wildcard`, `poll`, `json`):

```json
{
  "src": {"member_id": "…", "name": "git", "role": "out"},
  "dst": {"member_id": "…", "name": "git", "role": "in"},
  "kind": "git"
}
```

A WHY or WHERE sink accepts every cable into it. Each cable is a source that can publish a contract on that sink. Dragging that same pair again does not add a second cable. WHY is the request from WorkDispatcher or MergeManager. WHERE is the factory the work stage hands the package to. MODEL carries the model string. WORK is the older name and still loads.

WILDCARD and POLL cables are discrete events. `CableGraph.emit` on a source calls the callable bound to each cabled sink (`add_wildcard_pin` / `add_poll_pin` with `on_pulse=…`). A sink accepts its own kind. A WILDCARD source may also feed a POLL sink; a POLL source does not feed a WILDCARD sink. Pulse binds its WILDCARD sink to `PULSE`; `PULSE` emits on the WILDCARD source. WorkDispatcher, AutoIntegrate, and PRManager each bind their POLL sink to `poll_remote`. WorkDispatcher fetches labeled issues; AutoIntegrate fetches conflicting pulls; PRManager fetches mergeable pulls. None of them polls on a timer; the cable is the only clock. Callers own when that pulse runs. A WorkDispatcher label change waits for the next pulse. Downstream methods are whoever those sinks bound — the source does not name them.

JSON cables carry one JSON object. `emit_json` publishes that object on every cabled sink. A sink accepts only a JSON source. The sink's text field is a dotted path. Delivery calls the sink with the value at that path and keeps the JSON type. A blank path or a missing path does not call it. The path does not index into a list. Git Webhook is the source for a signed `pull_request` packet. It does not emit a pulse and does not publish WORK.

Missing pins (uninstalled node, renamed pin) are skipped on restore rather than refusing the graph.

### Engine interaction (brief)

`DisplayEngine` (the canvas panel's board, `engine.panel("canvas").board`) hosts members as `dpg.node` items, handles Catalog drop (world coords via a hidden reference node, then zoom + pan), typed cables (`callback` / `delink_callback` on the editor), wheel zoom, BE launch on drop, Delete-key removal, and periodic position sync into the model. The idle snap writes the display pose back only after the editor drag has stopped — a live drag is not fought. Node authors should implement behavior inside `FeSpec.build`, not by subclassing host lifecycle hooks. Native-graph FEs read and write pins through `samdesk_contracts.cables.current_graph()`.

---

## How the BE uses nodes (Supervisor)

1. The Supervisor BE refreshes backends with `discover_backends()`.
2. On `SUPERVISOR:LAUNCHREQUEST`, if that BE type is already running the supervisor keeps the existing process. Otherwise it assigns a `unique_id`, resolves `get_backend(node_endpoint)`, redirects stdout/stderr to `metrics/{session}/{endpoint}.md`, injects `SAMDESK_*` env, withholds every secret `BeSpec.secrets` does not name, and writes `RUNNINGNODES:<unique_id>` (`status=running`, PID, `log_path`, …).
3. A reaper marks natural exits as `status=exited`, publishes `NODEEXIT`, and keeps the hash until Stop. `SUPERVISOR:KILLREQUEST` tears down (if needed) and `DEL`s the hash. See `SamDesk-Contracts/redis/supervisor.md`.

Callers outside the canvas can use `samdesk_contracts.SupervisorClient` (`launch_node`, `kill_node`, `list_running`, `get_running`, `kill_all_running`, `redis_ok`, `backend_ok`).

---

## Logging standard

Session transcripts, agent traces, and performance reports live at the **worktree** `metrics/` (sibling of `Docs/` and `Nodes/`), not under `SamDesk-Canvas/`. A session is one **Supervisor generation**, not a canvas open: `ensure_supervisor_running()` creates a new timestamp folder only when it actually spawns a Supervisor. If Supervisor is already alive, canvas reopen appends to the same session. Files are born in their session folder and are never moved (BEs hold those files open).

```text
metrics/
  CURRENT                      # JSON pointer (session, started_at, supervisor_pid)
  README.md
  2026-08-17T20-55-03Z/
    supervisor.md
    canvas.md
    cloud_factory.md
  Traces/
    <graph>/issue-<n>/<agent_id>.jsonl
    <graph>/issue-<n>/<agent_id>.log
  perf/
    fps.log                    # frame rate and dropped-frame lines
```

Read `metrics/CURRENT`, then that folder. Older timestamp folders are previous generations.

| Half | Where diagnostics go |
|------|----------------------|
| **BE** | stdout/stderr → Supervisor file `metrics/{session}/{endpoint}.md` (one file per node per session, append; launch/exit banners carry `unique_id`); prefer `samdesk_contracts.configure_node_logging()` |
| **FE / canvas** | Module logger. Canvas appends `canvas.md`. A failure an FE handles on the graph (status line, lamp, chat) is also written with `log_fe_error` on the `samdesk.canvas` logger, and an uncaught frame callback is logged the same way. The same node and message is written once until `clear_fe_error`. Host reports uncaught `FeSpec.build` / BE-launch failures instead of swallowing them silently. |
| **FPS** | `metrics/perf/fps.log` only, one file for every session. Past a megabyte the oldest half is dropped. The engine does not write `fps N` or `alert: dropped N frame(s)` into `canvas.md`. |

Helpers: `begin_log_session` / `attach_log_session` / `session_log_path` / `log_fe_error` / `clear_fe_error` in `samdesk_contracts`. Env: `SAMDESK_LOGS_ROOT` (`metrics/` home), `SAMDESK_LOGS_DIR` (live session folder).

Logging handlers redact secret values (`[redacted:NAME]`, see [`secrets.md`](secrets.md)). A trace record is redacted the same way before it is published. A BE's raw `print` and a child process's output reach the file unredacted, so use the logger.

Agent-run traces live beside the sessions, not inside them: `metrics/Traces/<graph>/issue-<n>/<agent_id>.jsonl`, one JSON object per line (`samdesk_contracts.trace`). A trace is the full record of one cloud agent run: prompt, whole assistant and thinking blocks, and tool calls with args and results. Agent dialogue goes only to the trace; session logs keep the short operating lines (status, usage, stream errors, cost). Writers publish to Redis db 1 (`AGENTTRACE` records, `AGENTLOG` session lines); the Engine's trace-sync thread files them here, the lines as `<agent_id>.log`. See `SamDesk-Contracts/redis/README.md` (Agent traces). Redis keeps a capped stream; the files are one per agent and are not rotated or pruned yet.

Display-stack logs stay outside this tree: `/tmp/selkies.log`, `/tmp/xvfb.log`, and `/tmp/pulseaudio.log`. They belong to the container entrypoint, not a Supervisor session.

Do **not** put log line bodies on Redis streams.

Typical Redis path after an FE drop that also has a BE:

1. Caller `XADD`s `SUPERVISOR:LAUNCHREQUEST` with `node_endpoint` and `parameters` (JSON object of `FeSpec.backend_parameters`, or `""` when empty)
2. Supervisor BE consumes the stream, injects `SAMDESK_PARAMETERS`, and registers `RUNNINGNODES:<unique_id>`
3. There is no ack channel — observe `RUNNINGNODES:*` if confirmation is needed

---

## Minimal checklist for a new node

1. Create `Nodes/<Name>/` with `pyproject.toml` depending on `samdesk-contracts`.
2. Add `<name>_node.py` with `get_fe_spec()` / `get_be_spec()` returning `FeSpec` and/or `BeSpec`. Add `get_tool_spec()` when the node exposes tools.
3. Register `[project.entry-points."SamDesk.nodes"]`. That row is the manifest.
4. If the node reads a credential, list it in `secrets.yaml`, read it with `get_secret`, and pass `secrets=load_secret_names(__file__)` on its `BeSpec`. `tests/test_secret_policy.py` fails on an undeclared read.
5. If the node imports something `requirements.txt` does not already install, add it there and rebuild with `python scripts/up.py` (and reinstall the host `.venv`). Otherwise restart the canvas.
6. FE appears in Catalog; BE is launchable by endpoint once the Supervisor BE is alive. Supervisor puts the node directory on `PYTHONPATH` before `Popen`.
