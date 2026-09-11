# Salvage Manifest: MegaDesk

SOURCE_REPO is `C:/Users/SMICTUS/Desktop/MegaDesk`. This map is of the current implementation, not the folder tree. Nested folders under `Nodes/` group related packages; they do not merge them.

Installable packages today: `megadesk-contracts`, `megadesk-canvas` (owns `engine*` and `supervisor*`), `work-dispatcher`, `auto-integrate`, `pr-manager`, `cloud-factory`. Productivity nodes never import each other in production. Everything else hangs off `megadesk_contracts`.

## Modules

### Node protocol (FeSpec / BeSpec / discovery / parameters)

- **Identity / path**: `MegaDesk-Contracts/megadesk_contracts/exec_spec.py`, `discovery.py`, `parameters.py`. Entry-point group `MegaDesk.nodes`. Canonical write-up: `Docs/node_protocol.md`.
- **Responsibility**: Describe how a node is discovered and hosted — `FeSpec` for canvas FE, `BeSpec` for Supervisor argv, `parameters.yaml` names folded into a spec at graph load.
- **Inbound / outbound**:
  - Inbound: Canvas catalog (`engine/megadesk_registry.py`), Supervisor BE (`supervisor/engine.py` `discover_backends` / `get_backend`), every node’s `*_node.py`, tests (`tests/test_exec_specs.py`, `tests/test_parameters.py`).
  - Outbound: `importlib.metadata.entry_points` only. Specs are dataclasses; `FeSpec.build` is a callable into the node package.
- **Coupling notes**: Discovery only sees **installed** entry points (`pip install -e`). Canvas caches specs in process-global `_FRONTENDS`; graph members re-enter `load_fe_spec(name, parameters)` rather than reuse the cache. `FeSpec.backends` is the only FE→BE trigger the host understands. Parameter packets travel as JSON on `SUPERVISOR:LAUNCHREQUEST` and as `MEGADESK_PARAMETERS` in the BE env. Magic strings: group `"MegaDesk.nodes"`, kinds `"machine"` / `"cloud"` (all current nodes are machine).
- **Seams**:
  - **MegaDesk.nodes entry point** (package / assembly): each node exports `get_fe_spec()` / `get_be_spec()`; return `None` for an unused half. Highly separable as a plugin API; host never imports a node by name.
  - **FeSpec hosted-shell contract** (interface / protocol): `build(parent, *, tag_prefix, width, height)` fills a host content parent; cleanup via `dpg.set_item_user_data`. Separable if the host keeps that signature.
  - **Graph parameter packet** (data): declared names in `parameters.yaml`; `normalize_parameters` / `parameters_to_json` / `parameters_from_env`. Separable as a kv map.
- **Proof it works**: `tests/test_exec_specs.py`, `tests/test_parameters.py`. Integration drops go through the same `get_fe_spec` path via `CanvasHarness`.

### Canvas host (graph chrome + member hosting)

- **Identity / path**: `MegaDesk-Canvas/` — `main.py` (`build_canvas`), `engine/display_engine.py`, `engine/megadesk_member.py`, `engine/megadesk_registry.py`, `engine/graph_model.py`, `engine/graph_bar.py`, `engine/icons.py`, `supervisor/panel.py` (right-hand operator chrome, not a Catalog node). Boot from worktree: `run_canvas.py`.
- **Responsibility**: Dear PyGui `node_editor` that discovers FEs, hosts them as native `dpg.node` items, persists a members-only graph, and `XADD`s BE launches when a hosted `FeSpec` lists `backends`.
- **Inbound / outbound**:
  - Inbound: operator (`python MegaDesk-Canvas/main.py` / `run_canvas.py`), `CanvasHarness` (`from main import build_canvas`), docker/noVNC image.
  - Outbound: `megadesk_contracts` (discovery, `FeSpec`, `SupervisorClient`, `ensure_supervisor_running`, `frame_pump`, log session, `flush_live_redis_pair`). Does not import any node package by name. `supervisor.panel` talks to Supervisor over Redis, not in-process to the BE.
- **Coupling notes**: Graph persistence is **not** a separate module — `GraphModel` imports `MegaDeskMember` and `get_fe_spec`. `PROJECT_ROOT` is `engine/` → canvas → worktree (`Graphs/`). DPG tags are a shared chrome vocabulary (`graph_window`, `catalog_sidebar`, `graph_editor`, `megadesk::{member_id}::content`, payload type `MEGADESK_NODE`). `DisplayEngine._maybe_launch_backend` constructs a `SupervisorClient` per drop. Boot default-flushes live Redis 0/1 unless `DEV_FLUSH_MODE` is falsey. Viewport env: `MEGADESK_VIEWPORT_*`. Catalog registry `_FRONTENDS` is process-global. Canvas `main()` sets `MEGADESK_CANVAS_ROOT` so Supervisor cwd follows this checkout.
- **Seams**:
  - **`build_canvas(model, …)`** (facade): construction used by `main()` and the integration harness. Separable as the host’s public constructor; still owns a live DPG context.
  - **Catalog drop / `FeSpec.build`** (interface / protocol): drop payload `megadesk:<name>` → member → host content parent. Separable at the spec; host-specific tags and `NODE_EDITOR` are not.
  - **Graph document** (data): `Graphs/*.json` plus `Graphs/CURRENT`. Discriminator `type: "megadesk"`. Members carry `node_name`, `position`, `parameters`, `data`. File shape is separable; load path is not (rebuilds live FEs).
  - **FE→BE launch** (event / message): host reads `FeSpec.backends` and `XADD`s `SUPERVISOR:LAUNCHREQUEST` via `SupervisorClient.launch_node`. Separable as a client call; skipped if Redis or Supervisor is down.
  - **Operator panel** (facade): `build_supervisor_panel` is canvas chrome over `SupervisorClient` + `discover_backends` + session log paths. Not a node.
- **Proof it works**: `tests/test_canvas_harness.py`, `tests/test_graph_model.py`, `tests/test_graph_bar.py`, `tests/test_supervisor_panel.py`, `tests/test_canvas_root.py`. Canvas tests need a desktop session (not headless).

### Supervisor process manager

- **Identity / path**: `MegaDesk-Canvas/supervisor/` — `__main__.py` (`python -m supervisor` / console script `megadesk-supervisor`), `engine.py` (`ExecutionEngine`), `stream_server.py`, `process_registry.py`, `redis_provision.py`. Canvas infrastructure, not a Catalog / `MegaDesk.nodes` entry.
- **Responsibility**: Singleton BE that consumes launch/kill streams, `Popen`s `BeSpec.argv`, tees stdout/stderr into `Logs/{session}/{endpoint}.md`, writes `RUNNINGNODES:<unique_id>`, reaps, and may Docker-provision loopback Redis.
- **Inbound / outbound**:
  - Inbound: canvas boot (`ensure_supervisor_running`), operator panel Start, `scripts/down.py` (compose down).
  - Outbound: `discover_backends` / `get_backend`, `NodeRuntime` heartbeat/shutdown keys, log session, Redis pair, `subprocess.Popen`. Launched BEs get `MEGADESK_UNIQUE_ID`, `MEGADESK_NODE`, `MEGADESK_LOG_PATH`, `MEGADESK_PARAMETERS`.
- **Coupling notes**: Redis provision lives here (`REDIS_CONTAINER`, loopback bind, optional Insight). Singleton `SUPERVISOR:SINGLETON` and TTL heartbeat `SUPERVISOR:ALIVE` (~5s) on DB 1. Consumer group `"supervisor"` on launch/kill streams. Process identity: Supervisor records `Popen.pid`; heartbeat pid is the node’s `os.getpid()` — trusted when they differ. `ensure_supervisor_running` lives in **contracts**, not this package, and spawns `python -m supervisor` with cwd from `resolve_canvas_root()`. Layout probe: a canvas is a directory with `supervisor/` and `main.py`.
- **Seams**:
  - **Supervisor control streams** (event / message): `SUPERVISOR:LAUNCHREQUEST`, `SUPERVISOR:KILLREQUEST`, `NODEEXIT` on ephemeral DB. Defined in `supervisor_client.py`; consumed here. Separable as a stream protocol.
  - **RUNNINGNODES registry** (data): hash per live `unique_id` on persistent DB. Source of truth for the operator panel and `SupervisorClient.list_running`.
  - **BeSpec launch** (process / service): `ProcessRegistry.launch_spec` — argv, cwd, env, log file. Separable as a subprocess runner if the env and log contract stay.
  - **Redis provision** (process / service): attach to `REDIS_URL` or start Docker Redis on loopback. Host-layout and Docker-specific.
- **Proof it works**: `tests/test_node_runtime.py` (heartbeat vs RUNNINGNODES), `tests/test_redis_provision.py`, `tests/test_log_session.py` (`instance_log_path`), `tests/test_supervisor_panel.py`. Full launch path is exercised when canvas tests drop `cloud_factory` with Redis up.

### Redis pair and Supervisor client

- **Identity / path**: `MegaDesk-Contracts/megadesk_contracts/supervisor_client.py`; docs `MegaDesk-Contracts/redis/README.md`, `redis/supervisor.md`.
- **Responsibility**: One Redis **pair** per MegaDesk process (ephemeral streams, persistent hashes), plus the client that writes Supervisor streams and the helper that boots the Supervisor BE.
- **Inbound / outbound**:
  - Inbound: canvas, Supervisor BE, every Redis-speaking node, pytest (`conftest` forces DBs 14/15), `scripts/down.py`.
  - Outbound: `redis` package, `subprocess` for `ensure_supervisor_running`, lazy imports of `parameters`, `node_runtime`, `paths`, `log_session`.
- **Coupling notes**: **God file.** Mixes URL/pair helpers (`REDIS_URL`, `resolve_redis_pair`, `redis_connect`), Supervisor stream **names**, `SupervisorClient`, live-pair `flush_live_redis_pair`, and spawning the canvas Supervisor. Config/env: `REDIS_URL` (default `redis://127.0.0.1:6379/0`), `MEGADESK_FACTORY_REDIS_URL`, `DEV_FLUSH_MODE` (default on for canvas boot). Live pair is always `(0, 1)`; pytest owns `(14, 15)` and must never be handed live 0/1. Windows `localhost` → `::1` timeout is a documented footgun. `ensure_supervisor_running` is a reverse dependency: contracts starts a module that lives in `megadesk-canvas`. Cyclic import with `node_runtime` (runtime imports this module; this module lazy-imports runtime).
- **Seams**:
  - **Redis pair** (data): `resolve_redis_pair()` / `redis_connect(url, db=…)`. Shared by Supervisor **and** CloudFactory. Not a module boundary — it is the shared store.
  - **`SupervisorClient`** (facade): `launch_node`, `kill_node`, `list_running`, `redis_ok`, `backend_ok`. Fire-and-forget streams; no ack channel. Separable as an IPC client.
- **Proof it works**: `tests/test_redis_pair.py`. Stream field names also asserted in `tests/test_wire_contract.py` only for factory streams; Supervisor key names are in `test_supervisor_on_wire_key_names`.

### Cloud factory wire

- **Identity / path**: `MegaDesk-Contracts/megadesk_contracts/wire/` — `cloud.py`, `signal.py`, `factory.py`, `_fields.py`.
- **Responsibility**: Canonical Redis payload shapes for factory work. Nodes must not ship `redis_packets.py`.
- **Inbound / outbound**:
  - Inbound: WorkDispatcher and AutoIntegrate (publish), CloudFactory manager + FE (consume / display), tests and fakes.
  - Outbound: Redis via callers; `signal.publish_fields` / `FieldInbox` for pub/sub. Status vocabulary is independent of Cursor.
- **Coupling notes**: Execution signal is **PUBLISH** on channel `CLOUDORDER`; the stream of the same name is a **reference store** — leftover stream entries must not start work. Success of a cloud run is a GitHub PR (merge-check), not `CLOUDFINISHED`. `CLOUDFINISHED` is failure/cancel. Runs live on DB 1 as `CLOUDRUN:<agent_id>` (`bc-` prefix). Shared statuses: `queued`, `running`, `finished`, `error`, `cancelled`, `startup_error`. `DEFAULT_STARTING_REF = "dev"`, `DEFAULT_MODEL = "auto"`. All field values are strings; booleans `"true"` / `"false"`.
- **Seams**:
  - **CLOUDORDER signal + stream** (event / message): `publish_cloudorder` / `cloudorder_fields` / `parse_cloudorder`. Separable; both gates and the factory import the same helpers.
  - **CLOUDRUN hash / CLOUDFINISHED stream** (data + event / message): factory registry that outlives the BE process.
  - **Run status vocabulary** (data): `wire.factory.normalize_status`. Protocol-level; CloudFactory maps Cursor words onto it.
- **Proof it works**: `tests/test_wire_contract.py` (no GUI, no Redis). Field sets also hardcoded in `tests/conftest.py` (`CLOUDORDER_CANONICAL_FIELDS`, etc.).

### AgentFactory protocol

- **Identity / path**: `MegaDesk-Contracts/megadesk_contracts/factory.py`, `agent_errors.py`.
- **Responsibility**: Launch / poll / cancel surface so a graph can hand work to a factory without knowing Cursor. `AgentStartupError` (never ran, retry safe) vs other `AgentError` / `AgentRunError` (may have started).
- **Inbound / outbound**:
  - Inbound: `CloudFactoryManager.runtime.CursorCloudFactory`, `megadesk_contracts.testing.fakes.FakeCloudFactory`, `tests/test_factory_protocol.py`.
  - Outbound: optional lazy `cursor_sdk` in `prompt_payload` only (images).
- **Coupling notes**: Order is a `Mapping`, not a dataclass. Cloud-specific fields are validated by `wire.cloud.parse_cloudorder` **before** they reach the runtime. `RunStatus.result` is a PR URL.
- **Seams**:
  - **`AgentFactory` protocol** (interface / protocol): three verbs. This is the pinch point that makes CloudFactory testable without a paid VM. Highly separable; only one implementer in-repo.
- **Proof it works**: `tests/test_factory_protocol.py`. Fake is driven from `tests/test_cloudfactory_flow.py` via the `cloud_factory` fixture.

### CloudFactory (FE + BE)

- **Identity / path**: `Nodes/Factory/CloudFactory/` — entry `cloud_factory_node.py` (`cloud_factory`), FE `cloud_factory_frontend/`, BE `CloudFactoryManager/` (`python -m CloudFactoryManager`). Package `cloud-factory`. Optional extra `[canvas]` for Dear PyGui.
- **Responsibility**: Consume `CLOUDORDER`, launch a Cursor cloud agent (`AgentFactory`), persist `CLOUDRUN:<agent_id>`, monitor runs in the FE. Does not take a GitHub URL or issue text from its own panel.
- **Inbound / outbound**:
  - Inbound: WorkDispatcher / AutoIntegrate via Redis; canvas hosts FE and launches BE because `FeSpec.backends = ("cloud_factory",)`.
  - Outbound: `wire.cloud` / `FieldInbox`, Redis pair, `cursor_sdk` (lazy in `runtime.py`), `NodeRuntime` in `__main__.py`. Does not import other nodes.
- **Coupling notes**: Two clocks in `manager.py` — order poll vs run poll (10s). Pub/sub is the only execution signal. Runtime uses `AsyncClient.launch_bridge` on a dedicated loop thread (Windows pipe/`select` workaround). Prompt template `CLOUD_PROMPT` is in `runtime.py`. FE `_LIVE` dict keyed by DPG tag prefix; polls Redis and `frame_pump`. `cursor_sdk` is a hard package dependency even when the FE-only extra is unused. Env: same `REDIS_URL` as everyone else.
- **Seams**:
  - **CLOUDORDER / CLOUDRUN / CLOUDFINISHED** (event / message) — see Cloud factory wire.
  - **`CursorCloudFactory` as `AgentFactory`** (interface / protocol) — injectable `runtime=` on the manager (tests pass `FakeCloudFactory`).
  - **FeSpec / BeSpec** (package / assembly) — FE+BE node; BE argv is `sys.executable -u -m CloudFactoryManager` with cwd = package root.
- **Proof it works**: `tests/test_cloudfactory_flow.py` (real manager + fake runtime + Redis 14/15), `tests/test_factory_protocol.py`, canvas FE tests in the same file (`test_processed_orders_and_live_agents_share_the_factory_layout`, lamp/reject). No live Cursor VM in CI.

### WorkDispatcher

- **Identity / path**: `Nodes/HumanGates/WorkDispatcher/` — `work_dispatcher_node.py`, `work_dispatcher_app.py`, `parameters.yaml`. Entry `work_dispatcher`. FE-only (`get_be_spec` → `None`).
- **Responsibility**: Human gate: list GitHub issues with a target label (default `agent-ready`) and, on press, publish a `CLOUDORDER` (empty `ref` → factory default `dev`) then relabel the issue `in-progress`.
- **Inbound / outbound**:
  - Inbound: canvas Catalog / graph parameters `GIT_URL`, `ISSUE_LABEL`, `MAX_DEPTH`.
  - Outbound: `human_gate` (issues, labels, `relabel_issue`), `wire.cloud.publish_cloudorder`, Redis ephemeral, `frame_pump`. Does not import CloudFactory or AutoIntegrate.
- **Coupling notes**: `_LIVE` instance map. Background poll thread + DPG drain via `frame_pump`. Model combo maps UI levels (`low`/`medium`/`high`) onto concrete model ids in the app, not in the wire module. Token: `GH_TOKEN` / `GITHUB_TOKEN` via `human_gate`. Ticket DPG payload type `WD_TICKET`. Sequence/reorder is local FE state (`read_sequence`).
- **Seams**:
  - **FeSpec + parameters.yaml** (package / assembly).
  - **CLOUDORDER publish** (event / message).
  - **GitHub issue list / relabel** (facade) — `human_gate` with injectable `github_request`.
- **Proof it works**: `tests/test_nodeflow.py` (T1/T2 dispatch payloads), `tests/test_humangate_flow.py` (H1 labels, H5 empty ref), `tests/test_work_dispatcher_sequence.py`, `tests/test_cloudfactory_flow.py::test_work_dispatcher_publishes_a_canonical_cloudorder`. GitHub is `FakeGh`.

### AutoIntegrate

- **Identity / path**: `Nodes/HumanGates/AutoIntegrate/` — `auto_integrate_node.py`, `auto_integrate_app.py`, `parameters.yaml`. Entry `auto_integrate`. FE-only.
- **Responsibility**: Human gate: list open PRs whose merge-check `mergeable` failed and, on press, publish a `CLOUDORDER` with `ref` set to the PR’s own branch. Clicked rows go stale so a later poll cannot double-dispatch.
- **Inbound / outbound**:
  - Inbound: canvas; parameters `GIT_URL`, `MAX_DEPTH`.
  - Outbound: `human_gate.list_merge_prs` (failure), `publish_cloudorder`, Redis, `frame_pump`. No import of WorkDispatcher or CloudFactory.
- **Coupling notes**: Same FE patterns as WorkDispatcher (`_LIVE`, poll thread, depth) but **no shared UI base class** — documented on purpose. Fix prompt `FIX_INSTRUCTIONS` is local. Merge-check name `"mergeable"` is duplicated in `.github/workflows/merge-check.yml`. Fallback: native GitHub `mergeable` when the check is absent.
- **Seams**:
  - **FeSpec + parameters.yaml** (package / assembly).
  - **CLOUDORDER with `ref`** (event / message) — the branch is the whole reason this node exists separately.
  - **`list_merge_prs(..., MERGE_CHECK_FAILURE)`** (facade).
- **Proof it works**: `tests/test_humangate_flow.py` (H2/H3/H4), `tests/test_max_depth.py`, merge-check unit tests in `tests/test_merge_check.py`.

### PRManager

- **Identity / path**: `Nodes/PRManager/` — `pr_manager_node.py`, `pr_manager_app.py`, `parameters.yaml`. Entry `pr_manager`. FE-only. **Does not speak Redis.**
- **Responsibility**: List open PRs whose merge-check succeeded (or native `mergeable` if the check is missing), pull the PR into a gitignored Scope clone, open in browser / VS Code / Cursor.
- **Inbound / outbound**:
  - Inbound: canvas; parameters `GIT_URL`, `MAX_DEPTH`.
  - Outbound: `human_gate.list_merge_prs` (success), `megadesk_contracts.repo` (`safe_repo_name`, clone helpers), local `git` / editor CLIs, `webbrowser`. Env `PR_SCOPE_ROOT` (tests) / `SCOPE_ROOT` (repo helper default).
- **Coupling notes**: Same depth/list FE pattern as AutoIntegrate without a shared widget kit. Checkout is disposable look-at-the-work, not an agent worktree. Editor launch shells out to `code` / `cursor`.
- **Seams**:
  - **FeSpec + parameters.yaml** (package / assembly).
  - **Merge-check success list** (facade) — same `list_merge_prs` as AutoIntegrate, opposite verdict.
  - **Scope clone** (process / service) — `pull_pr` / `repo.ensure_clone`-style git. Local filesystem; `GitFloor` in tests.
- **Proof it works**: `tests/test_nodeflow.py` (T4/T5/T7/T9), `tests/test_pr_manager_scope.py`, `tests/test_max_depth.py`.

### Human-gate GitHub reads

- **Identity / path**: `MegaDesk-Contracts/megadesk_contracts/human_gate.py`.
- **Responsibility**: One GitHub REST client for “which labels”, “which issues carry this label”, and “which PRs did merge-check mark mergeable / conflicting”. Shared by WorkDispatcher, AutoIntegrate, and PRManager. Deciding/dispatch is **not** shared.
- **Inbound / outbound**:
  - Inbound: the three FE apps; `FakeGh` patches `human_gate.github_request`.
  - Outbound: `urllib` to `https://api.github.com`; token `GH_TOKEN` / `GITHUB_TOKEN`. Imports `DEFAULT_STARTING_REF` from `wire.factory`.
- **Coupling notes**: `api` is looked up at call time so patching `github_request` is enough. Merge-check context string `"mergeable"` must match the workflow file. `GateIssue` / `GatePullRequest` dataclasses are the typed crossing.
- **Seams**:
  - **`github_request`** (facade): `(ok, payload, err)` over REST. This is the test cut (`FakeGh`).
  - **`list_labeled_issues` / `list_merge_prs` / `relabel_issue`** (interface / protocol): the read API the gates actually call.
- **Proof it works**: `tests/test_human_gate_github.py`, `tests/test_merge_check.py`. Integration uses `fake_gh` in `conftest`.

### Disposable repo clones (Scope)

- **Identity / path**: `MegaDesk-Contracts/megadesk_contracts/repo.py`.
- **Responsibility**: Shallow, allowlisted clones for nodes that only need to look at code (PRManager Scope).
- **Inbound / outbound**: Inbound PRManager (+ tests). Outbound: `git` subprocess; `DEFAULT_STARTING_REF` from `wire.factory`. Env `SCOPE_ROOT`.
- **Coupling notes**: Not used by CloudFactory (Cursor clones on its VM). `safe_repo_name` is the shared directory sanitizer. GitHub URL parse overlaps conceptually with `human_gate.parse_github_repo` / CloudFactory `canonical_github_repo` — three URL parsers exist.
- **Seams**: **`ensure_clone` / `refresh_clone`** (process / service). Separable git helper; host paths (`Scope/`) are env-configured.
- **Proof it works**: `tests/test_pr_manager_scope.py` with `GitFloor`.

### NodeRuntime (BE heartbeat / kill switch)

- **Identity / path**: `MegaDesk-Contracts/megadesk_contracts/node_runtime.py` (+ `node_logging.py` for stdout config).
- **Responsibility**: Every Python BE heartbeats `NODEHB:<unique_id>` (~5s, TTL ~15s) and exits when `NODE:SHUTDOWN` / `NODE:SHUTDOWN:<unique_id>` is `1` or Redis is gone.
- **Inbound / outbound**: Inbound CloudFactory `__main__` (`NodeRuntime.from_env`), Supervisor reaper/`is_reported_node_alive`. Outbound: persistent Redis via `supervisor_client.redis_connect`. Process-global `_CURRENT`.
- **Coupling notes**: Env `MEGADESK_UNIQUE_ID`, `MEGADESK_NODE`, `MEGADESK_LOG_PATH`. Cycle with `supervisor_client`. Losing Redis is an informal kill-all.
- **Seams**:
  - **Heartbeat hash + shutdown keys** (event / message + process / service). Separable as a sidecar contract any BE can wrap `main` with.
- **Proof it works**: `tests/test_node_runtime.py`.

### Log sessions

- **Identity / path**: `MegaDesk-Contracts/megadesk_contracts/log_session.py`, `paths.py`. Worktree `Logs/` (not under the canvas package).
- **Responsibility**: One Supervisor **generation** = one timestamp folder; `Logs/CURRENT` is a JSON pointer. Canvas open does not rotate. One `{node}.md` per node per session; files are never moved.
- **Inbound / outbound**: Inbound `ensure_supervisor_running`, Supervisor `__main__`, `ProcessRegistry`, canvas `main` (`canvas.md`), operator Logs tab. Outbound: filesystem. Env `MEGADESK_LOGS_ROOT`, `MEGADESK_LOGS_DIR`, `MEGADESK_CANVAS_ROOT`.
- **Coupling notes**: `resolve_canvas_root()` probes canvas layout and may `import supervisor` (contracts → canvas package). Fallback path is “contracts sibling `MegaDesk-Canvas/`”. `resolve_worktree_root()` is `canvas_root.parent` — assumes the monorepo layout.
- **Seams**:
  - **`begin_log_session` / `attach_log_session` / `session_log_path`** (data + facade). Separable files; root discovery is host-layout coupled.
- **Proof it works**: `tests/test_log_session.py`, `tests/test_canvas_root.py`. Pytest autouse fixture redirects `MEGADESK_LOGS_ROOT` to tmp.

### Frame pump

- **Identity / path**: `MegaDesk-Contracts/megadesk_contracts/frame_pump.py`.
- **Responsibility**: One process-global Dear PyGui per-frame drain shared by every hosted FE (and the Supervisor panel).
- **Inbound / outbound**: Inbound WorkDispatcher, AutoIntegrate, PRManager, CloudFactory FE, supervisor panel, `CanvasHarness` / tests. Outbound: `dpg.set_frame_callback`. Canvas `main()` and the harness call `reset()` on context teardown.
- **Coupling notes**: **Shared mutable singleton.** Module state outlives `destroy_context()`. Whoever owns the DPG context must `reset()`. Not a SEAM so much as a host service FEs must join.
- **Seams**:
  - **`register` / `unregister` / `reset`** (facade). Separable API; the implementation is inherently one-pump-per-process.
- **Proof it works**: `tests/test_frame_pump.py`, `tests/test_canvas_harness.py` (`test_first_node_on_an_empty_board_still_updates`, `test_two_frontends_share_one_live_pump`).

### Integration test harness

- **Identity / path**: `MegaDesk-Contracts/megadesk_contracts/testing/` (`harness.py`, `driver.py`, `fakes.py`, `gitfloor.py`). Suite: `tests/` + `tests/conftest.py`. Doc: `Docs/integration_testing.md`.
- **Responsibility**: Boot the real canvas in-process, address widgets, fire real callbacks, pump frames, and cut GitHub / Cursor with fakes. Imports **nothing** from any node; callers inject modules.
- **Inbound / outbound**:
  - Inbound: repo-root pytest.
  - Outbound: **runtime import of canvas** (`engine.display_engine`, `engine.graph_model`, `engine.megadesk_registry`, `main.build_canvas`). `conftest` prepends this worktree’s source dirs to `sys.path` so tests hit the checkout, not a stale editable install. Redis 14/15 only.
- **Coupling notes**: Reverse dependency: a contracts subpackage constructs the canvas. Off-screen viewport (not minimized) — needs a desktop. `FakeGh` / `FakeCloudFactory` / `GitFloor` are the three cuts. `fast_polling` monkeypatches each FE’s `POLL_INTERVAL_SEC`.
- **Seams**:
  - **`CanvasHarness`** (facade) — construction seam over `build_canvas`.
  - **`FakeGh` / `FakeCloudFactory`** (interface / protocol stand-ins) at `github_request` and `AgentFactory`.
- **Proof it works**: the suite is the proof (`tests/test_canvas_harness.py`, `test_nodeflow.py`, `test_humangate_flow.py`, `test_cloudfactory_flow.py`, …). This skill did not run it.

## Structure

How the modules sit:

```text
                    MegaDesk.nodes (entry points)
                              │
              ┌───────────────┼────────────────┐
              ▼               ▼                ▼
        Canvas host     Supervisor BE     Node packages
        (DPG graph)     (Popen + logs)    (FE and/or BE)
              │               │                │
              └─────── megadesk_contracts ─────┘
                       (protocol, wire, Redis pair,
                        human_gate, factory, pump)

WorkDispatcher ──CLOUDORDER──► CloudFactory ──PR on GitHub──► merge-check
AutoIntegrate  ──CLOUDORDER──► CloudFactory                    │
                                                               ├ success ► PRManager
                                                               └ failure ► AutoIntegrate
```

Named SEAMs (the marked boundaries):

| SEAM | SEAM_SHAPE | Crosses |
| --- | --- | --- |
| `MegaDesk.nodes` + `get_fe_spec` / `get_be_spec` | package / assembly | installed plugins ↔ canvas / Supervisor |
| `FeSpec.build` hosted shell | interface / protocol | canvas `dpg.node` ↔ node widgets |
| `build_canvas` | facade | `main` / `CanvasHarness` ↔ engine |
| Graph `members` JSON | data | `Graphs/` ↔ `GraphModel` |
| `SUPERVISOR:LAUNCHREQUEST` / `KILLREQUEST` / `NODEEXIT` + `RUNNINGNODES` | event / message + data | canvas / panel ↔ Supervisor BE |
| `SupervisorClient` | facade | any caller ↔ those streams |
| Redis pair (`REDIS_URL`, DBs N / N+1) | data | all processes; live 0/1, pytest 14/15 |
| `CLOUDORDER` pub/sub + stream | event / message | gates → CloudFactory |
| `CLOUDRUN:*` / `CLOUDFINISHED` | data + event / message | CloudFactory BE ↔ FE / graph |
| `AgentFactory` launch/poll/cancel | interface / protocol | manager ↔ Cursor runtime or `FakeCloudFactory` |
| `human_gate.github_request` | facade | gates / PRManager ↔ GitHub or `FakeGh` |
| `list_merge_prs` verdict | interface / protocol | AutoIntegrate (failure) vs PRManager (success) |
| `NodeRuntime` heartbeat / shutdown | process / service | BE process ↔ Supervisor |
| `frame_pump` | facade (global) | every FE ↔ one DPG pump |
| Log session `Logs/CURRENT` | data | Supervisor generation ↔ files / Logs tab |

Pinch points, cycles, god objects / shared state:

- **`megadesk_contracts` is the inbound hub.** Every product module imports it. The installable package is several FUNCTIONAL_MODULEs in one distribution; the public `__init__.py` re-exports almost all of them.
- **Redis pair is the shared mutable bus**, not a SEAM. Supervisor control plane and CloudFactory pipeline share live 0/1. A field rename or a FLUSHDB is cross-cutting. Canvas boot flushes that pair by default.
- **`supervisor_client.py` is a god file** (URL pair + Supervisor keys + client + flush + spawn `python -m supervisor`).
- **`frame_pump` is a process-global singleton.** Same for catalog `_FRONTENDS`, `NodeRuntime._CURRENT`, and each FE’s `_LIVE` dict.
- **Cycles / reverse deps:** `node_runtime` ↔ `supervisor_client`; `paths.resolve_canvas_root` may `import supervisor` (contracts → canvas); `testing.harness` imports canvas `main`/`engine` (contracts → canvas at test time); `ensure_supervisor_running` (contracts) Popen’s the canvas Supervisor package.
- **Host layout is assumed:** worktree contains `MegaDesk-Canvas/`, `Nodes/`, `Logs/`, `Graphs/`. GraphModel and `paths.py` both walk that shape. Discovery requires editable installs in the operator image (`docker/Dockerfile`) and Cloud Agent (`.cursor/install.sh`).
- **Three GitHub URL parsers** (`human_gate.parse_github_repo`, `repo.parse_github_clone_url`, `CloudFactoryManager.runtime.canonical_github_repo`) — overlapping, not a shared SEAM.
- **No production import cycle among nodes.** HumanGates/ and Factory/ are grouping folders only. WorkDispatcher / AutoIntegrate / PRManager share `human_gate` and similar list-UI patterns, not a common widget module.
- **Not a SEAM:** `DisplayEngine` is the canvas god object (drop, delete, launch, catalog, selection). Treat it as the host, not a cut line.

Ops around the product (not FUNCTIONAL_MODULEs): `scripts/` (`up.py` / `down.py` / Redis compose helpers), `docker-compose.yml` + `docker/Dockerfile` (operator desktop via Selkies), `.cursor/Dockerfile` (Cloud agent image). Proof for compose bind/loopback: `tests/test_docker_stack.py`.
