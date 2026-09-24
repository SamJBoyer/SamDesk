

Individual modules:
- MegaDesk canvas (`MegaDesk-Canvas/`): endless Dear PyGui canvas. Discovers FE nodes from `Nodes/**/pyproject.toml` (`MegaDesk.nodes` manifest) via `get_fe_spec()`. Owns Supervisor (BE started on launch via `ensure_supervisor_running()`; collapsible operator panel). Dropping a node that also has a BE `XADD`s `SUPERVISOR:LAUNCHREQUEST` over Redis. Graphs persist members, parameters, and typed `connections`. The mouse wheel zooms the graph only while the pointer is on empty canvas; over a node or side pane it scrolls that content. Catalog buttons use `FeSpec.icon` when that file loads; otherwise `render_node_icon(name)` in `engine/icons.py` draws a mark for the node. The operator image installs repo `requirements.txt` into `/opt/megadesk` and bind-mounts this worktree; it does not `pip install` nodes.
  - Supervisor (`MegaDesk-Canvas/supervisor/`): Canvas infrastructure — process lifecycle manager (`SUPERVISOR:LAUNCHREQUEST` / `SUPERVISOR:KILLREQUEST` / `RUNNINGNODES`). Not a Catalog node.

- Nodes (`Nodes/`): one folder per node. `iter_node_manifests()` reads `[project.entry-points."MegaDesk.nodes"]`. `apply_import_path()` puts those directories on `sys.path` and `PYTHONPATH`. `discover_frontends()` / `discover_backends()` / `discover_tools()` call `get_fe_spec` / `get_be_spec` / `get_tool_spec`. An installed entry point is used only when the tree has no row with that name.
  - Git (`Nodes/Git`): FE-only GIT source — a repo URL, a connection lamp, and a GIT out pin that feeds that URL to every cabled GIT sink. Sinks (WorkDispatcher, AutoIntegrate, PRManager) have no URL field; `connected_git_url` is the repo.
  - Pulse (`Nodes/Pulse`): FE-only WILDCARD timer and tap. Incoming WILDCARD calls `PULSE`; `PULSE` emits on the WILDCARD source. Output behavior is whatever those cables bind.
  - Agent / Squad (`Nodes/Agent`): FE-only prototype of a persistent agent as a compact node — bot face with cursor-tracking eyes, status lamp, token counter, WILDCARD in (WAKE) / out (done). Public methods `wake`, `status` (`agent_app` / `squad_app`, keyed by the hosted tag prefix). Identity comes from graph parameters `AGENT_NAME` / `AGENT_LABEL` / `AVATAR_SHAPE` / `AVATAR_COLOR` (`SQUAD_SIZE` for squads); everything else is faked — no backend, no Redis. Demo boards: `Graphs/crew.json` and `Graphs/squad_research.json` (the second fakes descend into the squad).
  - CloudFactory (`Nodes/Factory/CloudFactory`): FE + BE node — follows Cursor **cloud** agents to a PR. FE public methods: `list_queued_orders`, `list_running_cloud_agents`, `remove_queued_order`, `abort_cloud_agent` (ids from the list calls). Orders come from WorkDispatcher or AutoIntegrate; this panel does not take a GitHub URL or issue text. See [`Nodes/Factory/README.md`](Nodes/Factory/README.md).
  - CloudRemote (`Nodes/Factory/CloudRemote`): FE + BE node — the same cloud agent, launched onto a local machine chosen in the `remote_combo` dropdown. Same four FE methods. The selection is `CLOUDTARGET:<member id>` field `machine`; connected personal machines are published on `CLOUDMACHINES` field `names` (JSON list). Orders stay queued until a machine is selected. Live registry is `REMOTERUN:<agent_id>` (includes `machine`). Failure and cancel still write `CLOUDFINISHED`.
  - PRManager: FE-only Dear PyGui tool that lists open PRs whose merge-check `mergeable` status succeeded, pulls the tracked PR into a gitignored `Scope/`, and opens it in the browser, VS Code, or Cursor.
  - Human gates (`Nodes/HumanGates/`): the nodes where a person approves a step. See [`Nodes/HumanGates/README.md`](Nodes/HumanGates/README.md).
    - WorkDispatcher: FE-only tool that lists `agent-ready` GitHub issues and publishes a CLOUDORDER. It does not poll on a timer. A POLL sink (`poll_remote`) fetches that remote when a POLL or WILDCARD cable fires.
    - AutoIntegrate: FE-only tool that lists PRs whose merge-check `mergeable` status failed and orders CloudFactory to fix that pull request on the PR's own branch.

Shared contract: `megadesk-contracts` in `MegaDesk-Contracts/` (`FeSpec` / `BeSpec`, tree discovery, Supervisor client). Redis IPC docs live alongside it. Import it by putting `MegaDesk-Contracts/` on `PYTHONPATH` (the image entrypoint and `apply_import_path()` do this).

## Tests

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
- `push_dev_local` — pushes local `dev` to `origin/dev`, the branch factories start work from.


All clients connect via **`REDIS_URL`** (default `redis://127.0.0.1:6379/0`; see `DEFAULT_REDIS_URL` / `resolve_redis_url()` / `redis_connect()` in `megadesk_contracts`). Do not hardcode host/port. On Windows, avoid `localhost` in `REDIS_URL` — Docker Redis binds IPv4 only and `localhost` often hits a ~2s `::1` timeout per client. Streams and hashes share the database named by `REDIS_URL`.

- **SUPERVISOR:LAUNCHREQUEST** — consume `node_endpoint` + `parameters` (JSON object of graph kvps, or `""`); discover BE via the node manifest → `BeSpec`; `Popen` with `PYTHONPATH` (from `apply_import_path()`) and `MEGADESK_*` env (including `MEGADESK_PARAMETERS`). Each BE type is a singleton: a second request for a `node_endpoint` that is already running keeps that process.
- **SUPERVISOR:KILLREQUEST** — match `node_endpoint` + `unique_id`, graceful→force shutdown, `DEL` the RUNNINGNODES hash
- **NODEEXIT** — published on natural exit (metadata only; no log bodies)
- **WORK:<order_id>** — work-order hash (repo, ticket, title, model, instructions, graphtype, …). Dispatch is HSET then PUBLISH the Redis key on **WORK:<sink_id>** (the graph member that owns the WORK sink). Leftover hashes do not start work.
- CloudFactory `CLOUDFINISHED` (failure / cancel only)
- **SUPERVISOR:SINGLETON** — one-BE lock
- **SUPERVISOR:ALIVE** — heartbeat (TTL ~5s)
- **RUNNINGNODES:<unique_id>** — hash registry (`status`, PID, `log_path`, …) for **alive** nodes only
- **NODEHB:<unique_id>** — node heartbeat (`pid`, `status`, TTL ~15s)
- **NODE:SHUTDOWN** / **NODE:SHUTDOWN:<unique_id>** — kill switch (`1` stops the BE; Redis down also stops it)
- **CLOUDRUN:<agent_id>** — CloudFactory run registry
- **REMOTERUN:<agent_id>** — CloudRemote run registry (`machine` plus the CLOUDRUN fields)
- **CLOUDMACHINES** — hash, field `names`: JSON list of personal machine display names
- **CLOUDTARGET:<sink_id>** — hash, field `machine`: CloudRemote dropdown selection

Every stream and hash is defined exactly once, in `megadesk_contracts.wire`, and imported by every writer. A node must never ship its own `redis_packets.py`. CloudFactory and CloudRemote report statuses from `wire/factory.py` and implement `megadesk_contracts.factory.AgentFactory` (launch / poll / cancel). Issue screenshots travel on the WORK hash as `pictures`. Private-repo `user-attachments` URLs 404 for Cursor; `resolve_issue_pictures` downloads the signed URL from the issue HTML body and `prompt_payload` sends those bytes inline.

Live Redis is never flushed except MegaDesk-Canvas boot when `DEV_FLUSH_MODE` is explicitly on (`1` / `true` / `yes` / `on`; unset and `0` / `false` / `no` / `off` stay off). That path calls `flush_live_redis()` before `ensure_supervisor_running()` so the new supervisor recreates groups and hashes on an empty DB. `python -m supervisor` alone does not flush. Ordinary pytest runs fence `REDIS_URL` to `redis://127.0.0.1:6390/0`. The `redis_client` fixture opts back into the operator URL and may flush that database, so pytest and a live Canvas should not share a Redis instance.