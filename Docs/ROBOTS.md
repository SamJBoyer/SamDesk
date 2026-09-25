

Individual modules:
- MegaDesk canvas (`MegaDesk-Canvas/`): endless Dear PyGui canvas. Discovers FE nodes from `Nodes/**/pyproject.toml` (`MegaDesk.nodes` manifest) via `get_fe_spec()`. Owns Supervisor (BE started on launch via `ensure_supervisor_running()`; collapsible operator panel). Dropping a node that also has a BE `XADD`s `SUPERVISOR:LAUNCHREQUEST` over Redis. Graphs persist members, parameters, and typed `connections`. The mouse wheel zooms the graph only while the pointer is on empty canvas; over a node, a side pane, or the open graph list it scrolls that content. Catalog buttons use `FeSpec.icon` when that file loads; otherwise `render_node_icon(name)` in `engine/icons.py` draws a mark for the node. Dropping a node applies the current zoom to its theme and board before the next wheel notch. The operator image installs repo `requirements.txt` into `/opt/megadesk` and bind-mounts this worktree; it does not `pip install` nodes.
  - Supervisor (`MegaDesk-Canvas/supervisor/`): Canvas infrastructure — process lifecycle manager (`SUPERVISOR:LAUNCHREQUEST` / `SUPERVISOR:KILLREQUEST` / `RUNNINGNODES`). Not a Catalog node.

- Nodes (`Nodes/`): one folder per node. `iter_node_manifests()` reads `[project.entry-points."MegaDesk.nodes"]`. `apply_import_path()` puts those directories on `sys.path` and `PYTHONPATH`. `discover_frontends()` / `discover_backends()` / `discover_tools()` call `get_fe_spec` / `get_be_spec` / `get_tool_spec`. An installed entry point is used only when the tree has no row with that name.
  - Git (`Nodes/Git`): FE-only GIT source — a repo URL, a connection lamp, and a GIT out pin that feeds that URL to every cabled GIT sink. Sinks (WorkDispatcher, AutoIntegrate, PRManager, GitIssueBuilder) have no URL field; `connected_git_url` is the repo.
  - Pulse (`Nodes/Pulse`): FE-only WILDCARD timer and tap. Incoming WILDCARD calls `PULSE`; `PULSE` emits on the WILDCARD source. Output behavior is whatever those cables bind.
  - Agent / Squad (`Nodes/Agent`): FE-only prototype of a persistent agent as a compact node — bot face with cursor-tracking eyes, status lamp, token counter, WILDCARD in (WAKE) / out (done). Public methods `wake`, `status` (`agent_app` / `squad_app`, keyed by the hosted tag prefix). Identity comes from graph parameters `AGENT_NAME` / `AGENT_LABEL` / `AVATAR_SHAPE` / `AVATAR_COLOR` (`SQUAD_SIZE` for squads); everything else is faked — no backend, no Redis. Demo boards: `Graphs/crew.json` and `Graphs/squad_research.json` (the second fakes descend into the squad).
  - CloudFactory (`Nodes/CloudFactory`): FE + BE node — follows Cursor **cloud** agents to a PR. FE public methods: `list_queued_orders`, `list_running_cloud_agents`, `remove_queued_order`, `abort_cloud_agent` (ids from the list calls). `MAX_DEPTH` grows the queued and running wells together with whichever list is longer, up to that many rows, then they scroll; the board stays two rows tall until there is more to show. Orders come from WorkDispatcher or AutoIntegrate; this panel does not take a GitHub URL or issue text. While a run is live, assistant, tool, status, and token-usage lines are appended to the process log (`cloud_factory.runtime`, filed as `Logs/{session}/cloud_factory.md`; CloudRemote lines land in `cloud_remote.md`). They are not hash fields. See [`Nodes/CloudFactory/README.md`](../Nodes/CloudFactory/README.md).
  - CloudRemote (`Nodes/CloudRemote`): FE + BE node — the same cloud agent, launched onto a local machine chosen in the `remote_combo` dropdown. Same four FE methods. The selection is `CLOUDTARGET:<member id>` field `machine`; connected personal machines are published on `CLOUDMACHINES` field `names` (JSON list). Orders stay queued until a machine is selected. One agent per machine: a `REMOTERUN` that is still `queued` or `running` (and has no `pr_url`) holds later orders in arrival order. They launch when that agent finishes (PR url stored), errors, or is aborted, or when the dropdown moves to a different idle machine. The worker itself runs on the hardware host (`agent worker start --name <name>`), not inside the MegaDesk container. `python -m CloudRemoteManager machines` lists the names the dropdown can show. Live registry is `REMOTERUN:<agent_id>` (includes `machine`). Failure and cancel still write `CLOUDFINISHED`.
  - PRManager: FE-only Dear PyGui tool that lists open PRs GitHub marks mergeable, pulls the tracked PR into a gitignored `Scope/`, and opens it in the browser, VS Code, or Cursor. A null `mergeable` stays off the list and does not clear a local dismiss. A failed read of that field is an error, not an empty list.
  - WorkDispatcher (`Nodes/WorkDispatcher`): FE-only tool that lists `agent-ready` GitHub issues, plus `agent-failed` ones (failure lamp, reason on the tooltip), and publishes a WORK hash. Clicking does not relabel. It does not poll on a timer. A POLL sink (`poll_remote`) fetches that remote when a POLL or WILDCARD cable fires. A failed ticket is dispatched again with the same click; nothing retries it on its own.
  - GitIssueBuilder (`Nodes/GitIssueBuilder`): FE-only chat. A GIT sink and one text field. Enter calls `file_issue`: a model rewrites the request into a title and body, then the node opens that GitHub issue on the cabled repo. A missing GitHub token fails before the model runs. Closing the node during that wait does not open the issue. Capturing the graph keeps an unchanged failure as a retry and does not file the same result again.
  - AutoIntegrate (title MERGEMANAGER) (`Nodes/AutoIntegrate`): FE-only, native-hosted merge board on the layout kit. It does not poll on a timer. A POLL sink (`poll_remote`) lists PRs GitHub marks `mergeable: false` when a POLL or WILDCARD cable fires. Pressing a row (`issue_btn_<pr>`) orders CloudFactory to fix that PR on its own branch with the node-level `model` combo. Row lamps: amber conflicting, pulsing cyan fixing (dispatched, disarmed until GitHub stops listing the PR), grey no head branch. A null `mergeable` is not a resolved conflict, so a dispatched PR stays fixing until GitHub scores it again. A failed read is an error, not an empty queue. `status_text` reads `Connected · N conflicts · M fixing`. The GIT sink sits on the status row, the WORK source on the model/depth row. `MAX_DEPTH` caps visible rows; the well shrinks to the rows that exist and hides when nothing conflicts.

Shared contract: `megadesk-contracts` in `MegaDesk-Contracts/` (`FeSpec` / `BeSpec`, tree discovery, Supervisor client). Redis IPC docs live alongside it. Import it by putting `MegaDesk-Contracts/` on `PYTHONPATH` (the image entrypoint and `apply_import_path()` do this).

## Node UI layout kit

`megadesk_contracts.layout` owns every node size and spacing decision (tokens from [`Docs/STYLE.md`](STYLE.md)):

- Tokens: `W_XS=160`, `W_S=170`, `W_M=216`, `W_L=220`, `W_XL=320` (`ALLOWED_WIDTHS` frozenset), `ROW_H=22`, `LAMP=16`, `ITEM_SPACING=(8, 5)`, `NODE_PADDING=(10, 8)`, `FRAME_PADDING=(4, 3)`, `ROUND_CONTROL=4`, `ROUND_NODE=7`.
- `node_body_theme()` — one cached Dear PyGui theme (spacing, padding, rounding, `chrome.py` colors). Bind it on the node's body attribute instead of a per-node theme.
- Builders (take `parent`, `tag`; return the tag; record size with the active `LayoutScope`): `status_line`, `row` (context manager), `button`, `combo`, `text_input`, `int_input`, `lamp(parent, tag, dot, color)`, `list_well(parent, tag, rows, row_h=ROW_H, width=W_XL)`, `list_row(parent, tag, cells, total=None)`, `tooltip(tag, text)`. Every builder takes `tooltip=`.
- `list_row` cells are `(kind, width, tag, {options})`; kind is `button` / `input` / `int` / `combo` / `lamp`. At most one cell uses `FLEX`; its width is `fit_width(*others, total=...)`, the only width math allowed. `is_flex(tag)` reports it. Inside a `list_well`, the default total is `well_inner_width` (the well's outer width minus frame padding on both sides) so the row does not scroll sideways. Pass `total=` to override. `apply_zoom` then refits that flex cell (`fitted_flex_width`) and the well (`fitted_well_height`) so wheel-zoom rounding cannot open a scrollbar. A default-height control uses `fitted_row_height` (the text control's snapped height when that is taller than `scaled_size(ROW_H)`). A lamp's drawlist is `LAMP` wide and that tall, with the dot centered.
- `LayoutScope()` — `with scope:` while building; then `zoomable_items()` for `bus.attach(zoomable=...)` and `apply_zoom` for `bus.attach(apply_zoom=...)` (scales recorded sizes, refits wells, lamp dots, and the body theme).
- Golden node: `Nodes/Git/git_app.py`.

`scripts/node_preview.py <name> [--state empty one many long] [--zoom 1.0 2.0] [--out DIR]` renders one catalog node alone and writes `preview/nodes/<name>_<state>_<zoom>.png`, cropped to the node. Needs a display: `docker compose exec canvas python scripts/node_preview.py git` in the container, `xvfb-run -a python scripts/node_preview.py git` on a Linux host. States beyond `empty` come from an optional private `preview_fixtures(state) -> dict | None` next to the node's app (`parameters` to build with, `feed(tag_prefix)` to fill the UI queue; `None` = state not offered). Redis and GitHub calls are stubbed to fail fast. The hosting code is `tests/node_harness.py` (`NodeStage`: `host`, `set_zoom`, `node_items`, `node_rect`, `screenshot`).

## Tests

`tests/test_layout_kit.py` checks the kit against `STYLE.md` without a display. `tests/test_node_layout.py` (`canvas`) renders every catalog node in each fixture state at zoom 1.0 and 2.0 and fails on clipped text, overflow past the node padding, bodies under 70% covered, off-token widths on interactive items or list wells, non-proportional zoom (±2px), and interactive items without a tooltip. Nodes not yet migrated sit in its `KNOWN_FAILING` xfail table; delete the entry when a node moves onto the kit. `git` may never be listed.

`pytest` from the repo root. The suite boots the real canvas on Xvfb, drops nodes from the Catalog, fires the widgets' real callbacks, and asserts the Redis payloads and git state that result — so bugs at module seams get caught mechanically. Canvas tests need `DISPLAY` and a local Redis. See [`Docs/integration_testing.md`](Docs/integration_testing.md).

## Environment

Project env for pytest is the repo `.venv` (Python 3.13), created with `python -m venv .venv` and `pip install -r requirements.txt -r requirements-dev.txt`. `.vscode/settings.json` points the interpreter at it. Operator Canvas is Docker: `python scripts/up.py` rebuilds when `requirements.txt` changes; node source is the compose bind-mount.

Redis defaults to `redis://127.0.0.1:6379/0` (`REDIS_URL`). On Windows, avoid `localhost` — Docker Redis binds IPv4 only and `localhost` often resolves to `::1` first, adding ~2s per client connect. Canvas boot flushes Redis only when `DEV_FLUSH_MODE` is explicitly `1` / `true` / `yes` / `on` (default off).

## Containers

`python scripts/up.py` runs Redis and MegaDesk-Canvas in Docker and publishes the Dear PyGui desktop through Selkies at [http://127.0.0.1:8082](http://127.0.0.1:8082). Redis stays on `127.0.0.1:6379` for host clients. See [`Docs/container.md`](Docs/container.md). A true-black Selkies tab with a healthy `megadesk-canvas` is the pixelflux `SOFTWARE_ENCODERS` mismatch — `docker compose exec canvas tail /tmp/selkies.log`.

## Scripts (`scripts/`)

- `up.py` — `docker compose up --build -d` (Canvas + Redis + Selkies).
- `down.py` — `docker compose down`.
- `launch.py` — start Docker Desktop if needed, `compose up -d` (rebuild only if that fails), wait for Selkies, open http://127.0.0.1:8082.
- `install_desktop_icon.py` — Windows `.lnk` on the desktop that runs `launch.py`.
- `start_redis.py` — starts the compose `redis` service (`127.0.0.1:6379`). Does not start Canvas.
- `stop_redis.py` — removes Redis containers without `compose down` of Canvas / Selkies.
- `preview.py` — capture/score the Selkies framebuffer.
- `node_preview.py` — render one node per state and zoom to `preview/nodes/*.png` (see Node UI layout kit).
- `push_dev_local` — pushes local `dev` to `origin/dev`, the branch factories start work from.


All clients connect via **`REDIS_URL`** (default `redis://127.0.0.1:6379/0`; see `DEFAULT_REDIS_URL` / `resolve_redis_url()` / `redis_connect()` in `megadesk_contracts`). Do not hardcode host/port. On Windows, avoid `localhost` in `REDIS_URL` — Docker Redis binds IPv4 only and `localhost` often hits a ~2s `::1` timeout per client. Streams and hashes share the database named by `REDIS_URL`.

- **SUPERVISOR:LAUNCHREQUEST** — consume `node_endpoint` + `parameters` (JSON object of graph kvps, or `""`); discover BE via the node manifest → `BeSpec`; `Popen` with `PYTHONPATH` (from `apply_import_path()`) and `MEGADESK_*` env (including `MEGADESK_PARAMETERS`). Each BE type is a singleton: a second request for a `node_endpoint` that is already running keeps that process.
- **SUPERVISOR:KILLREQUEST** — match `node_endpoint` + `unique_id`, graceful→force shutdown, `DEL` the RUNNINGNODES hash
- **NODEEXIT** — published on natural exit (metadata only; no log bodies)
- **WORK:<order_id>** — work-order hash (repo, ticket, title, model, instructions, graphtype, …). Dispatch is HSET then PUBLISH the Redis key on **WORK:<sink_id>** (the graph member that owns the WORK sink). A WORK sink accepts every cabled source. Each cable is a source that can publish a contract on that sink. Dragging that same pair again does not add a second cable. Leftover hashes do not start work.
- CloudFactory `CLOUDFINISHED` (failure / cancel only)
- **SUPERVISOR:SINGLETON** — one-BE lock
- **SUPERVISOR:ALIVE** — heartbeat (TTL ~5s)
- **RUNNINGNODES:<unique_id>** — hash registry (`status`, PID, `log_path`, …) for **alive** nodes only
- **NODEHB:<unique_id>** — node heartbeat (`pid`, `status`, TTL ~15s)
- **NODE:SHUTDOWN** / **NODE:SHUTDOWN:<unique_id>** — kill switch (`1` stops the BE; Redis down also stops it)
- **CLOUDRUN:<agent_id>** — CloudFactory run registry: `order_id`, `repo_url`, `title`, `status`, `pr_url`, `run_id`, `issue`, `repo`. `issue` is the GitHub issue number (empty when the order is not a ticket). `repo` is `owner/name`. Hashes written before those two fields still parse; the missing keys read as empty. The live transcript and token totals are process-log lines, not fields on this hash.
- **REMOTERUN:<agent_id>** — CloudRemote run registry (`machine` plus the CLOUDRUN fields, including `issue` and `repo`)
- **CLOUDMACHINES** — hash, field `names`: JSON list of personal machine display names
- **CLOUDTARGET:<sink_id>** — hash, field `machine`: CloudRemote dropdown selection

Issue labels are one state machine, written by CloudFactory and CloudRemote (they keep running when the canvas is closed), not by the dispatcher click:

`agent-ready` → `dispatched` when the order is accepted → `in-progress` when a `CLOUDRUN` is registered → `in-review` when the first PR URL is stored. The factory appends `Closes #<issue>` to that PR body. A launch that never starts, or a run that errors, goes to `agent-failed` with one short comment (no run ids, no logs). Operator reject / cancel goes back to `agent-ready`. About once a minute the factory resets a `dispatched` or `in-progress` issue that has no live run, no pending order, and no open PR, with the comment "lost track of run".

`.github/workflows/issue-lifecycle.yml` listens for `pull_request_target` `closed` on `dev`. A merge closes each issue named by `Closes` / `Fixes` / `Resolves #N` (`state_reason: completed`) and drops `dispatched` / `in-progress` / `in-review`. A pull closed without merging moves those issues to `agent-failed`. The job checks out the base ref only and does not run pull-request code. `dev` is not the default branch, so GitHub's own keyword closing does not fire. `scripts/backfill_issue_lifecycle.py` closes #155, #148, #150, and #144 and fails any other open `in-progress` issue.

Every stream and hash is defined exactly once, in `megadesk_contracts.wire`, and imported by every writer. A node must never ship its own `redis_packets.py`. CloudFactory and CloudRemote report statuses from `wire/factory.py` and implement `megadesk_contracts.factory.AgentFactory` (launch / poll / cancel). Issue screenshots travel on the WORK hash as `pictures`. Private-repo `user-attachments` URLs 404 for Cursor; `resolve_issue_pictures` downloads the signed URL from the issue HTML body and `prompt_payload` sends those bytes inline.

Live Redis is never flushed except MegaDesk-Canvas boot when `DEV_FLUSH_MODE` is explicitly on (`1` / `true` / `yes` / `on`; unset and `0` / `false` / `no` / `off` stay off). That path calls `flush_live_redis()` before `ensure_supervisor_running()` so the new supervisor recreates groups and hashes on an empty DB. `python -m supervisor` alone does not flush. Ordinary pytest runs fence `REDIS_URL` to `redis://127.0.0.1:6390/0`. The `redis_client` fixture opts back into the operator URL and may flush that database, so pytest and a live Canvas should not share a Redis instance.