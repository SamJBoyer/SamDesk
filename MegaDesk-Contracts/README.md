# Contracts

Central registry of MegaDesk cross-module contracts:

1. **Python package `megadesk-contracts`** — installable shared library (`FeSpec` / `BeSpec`, `MegaDesk.nodes` discovery, Supervisor Redis client, Dear PyGui frame pump).
2. **Wire modules** (`megadesk_contracts/wire/`) — one canonical definition per stream, with build and parse helpers, imported by both halves of a node. New streams belong here. A node must never ship its own copy.
3. **Redis docs** (`redis/`) — expected Redis package layouts and IPC conventions (DB 0 ephemeral / DB 1 persistent for Supervisor).
4. **Test harness** (`megadesk_contracts/testing/`) — drives a real canvas in-process so integration tests can cross GUI and stream seams. See [`Docs/integration_testing.md`](../Docs/integration_testing.md).

## Install

```bash
conda activate MEGADESK
pip install -e MegaDesk-Contracts
```

Import as:

```python
from megadesk_contracts import (
    FeSpec, BeSpec, frame_pump, SupervisorClient,
    DEFAULT_REDIS_URL, resolve_redis_url,
)
```

## Layout

| Path | Contents |
|------|----------|
| [`megadesk_contracts/`](megadesk_contracts/) | Installable Python package (`megadesk-contracts`) |
| [`megadesk_contracts/node_runtime.py`](megadesk_contracts/node_runtime.py) | `NodeRuntime` — 5s heartbeat + Redis kill switch for every Python BE |
| [`megadesk_contracts/parameters.py`](megadesk_contracts/parameters.py) | Graph parameter names (`parameters.yaml`) and the Redis/env JSON packet |
| [`megadesk_contracts/paths.py`](megadesk_contracts/paths.py) | `resolve_canvas_root()` / `resolve_logs_root()` — Supervisor cwd and worktree `Logs/` follow the running checkout |
| [`megadesk_contracts/log_session.py`](megadesk_contracts/log_session.py) | Supervisor-generation log sessions (`begin_log_session`, `Logs/CURRENT`, `{node}.md`) |
| [`megadesk_contracts/wire/`](megadesk_contracts/wire/) | `factory`, `cloud` — canonical stream field sets with build / parse helpers |
| [`megadesk_contracts/wire/factory.py`](megadesk_contracts/wire/factory.py) | The status vocabulary CloudFactory reports in, and `normalize_status` |
| [`megadesk_contracts/repo.py`](megadesk_contracts/repo.py) | `ensure_clone` / `refresh_clone` for disposable read-only clones |
| [`megadesk_contracts/agent_errors.py`](megadesk_contracts/agent_errors.py) | `AgentStartupError` (never ran, maybe retry) vs `AgentRunError` (ran and failed) |
| [`megadesk_contracts/factory.py`](megadesk_contracts/factory.py) | `AgentFactory` — the launch / poll / cancel surface, plus `RunHandle` / `RunStatus` |
| [`megadesk_contracts/human_gate.py`](megadesk_contracts/human_gate.py) | GitHub REST reads shared by WorkDispatcher, AutoIntegrate, and PRManager (issues, labels, merge-check PRs) |
| [`megadesk_contracts/testing/`](megadesk_contracts/testing/) | `CanvasHarness`, `NodeDriver`, `GitFloor`, and the fakes (`FakeGh`, `FakeCloudFactory`) — imports nothing from any node |
| [`redis/README.md`](redis/README.md) | Connection defaults, DB split, encoding rules, package index |
| [`redis/supervisor.md`](redis/supervisor.md) | Supervisor streams (DB 0), `RUNNINGNODES` / singleton / alive (DB 1) |

## Modules that speak Redis

| Module | Role |
|--------|------|
| **WorkDispatcher** | Publishes `CLOUDORDER` on DB 0 |
| **AutoIntegrate** | Publishes `CLOUDORDER` on DB 0, with `ref` set to the PR branch |
| **PRManager** | Does not speak Redis. Lists open PRs that are mergeable (merge-check `mergeable` success, or GitHub's native `mergeable` when that check is absent), pulls the tracked PR into a local Scope, and opens it in the browser, VS Code, or Cursor. |
| **Supervisor** (Canvas-owned, `MegaDesk-Canvas/supervisor/`) | Consumes `SUPERVISOR:LAUNCHREQUEST` / `SUPERVISOR:KILLREQUEST` on DB 0; writes `RUNNINGNODES:<unique_id>` + singleton/alive on DB 1. Bootstrapped by canvas startup via `ensure_supervisor_running()` — not a Catalog node. |
| **MegaDesk canvas (`MegaDesk-Canvas/`)** | On graph drop/open of a MegaDesk FE that also exposes a BE, `XADD`s `SUPERVISOR:LAUNCHREQUEST` with `FeSpec.backend_parameters`. |
| **CloudFactory** | Consumes `CLOUDORDER`, publishes `CLOUDFINISHED` on DB 0; owns `CLOUDRUN:<agent_id>` on DB 1 |
