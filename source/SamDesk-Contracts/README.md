# Contracts

Central registry of SamDesk cross-module contracts:

1. **Python package `samdesk-contracts`** — shared library (`FeSpec` / `BeSpec`, node discovery, Supervisor Redis client, Dear PyGui frame pump). Imported from `SamDesk-Contracts/` on `PYTHONPATH`.
2. **Wire modules** (`samdesk_contracts/wire/`) — one canonical definition per stream, with build and parse helpers, imported by both halves of a node. New streams belong here. A node must never ship its own copy.
3. **Redis docs** (`redis/`) — expected Redis package layouts and IPC conventions.
4. **Test harness** (`samdesk_contracts/testing/`) — drives a real canvas in-process so integration tests can cross GUI and stream seams. See [`docs/humans/specs/integration_testing.md`](../../docs/humans/specs/integration_testing.md).

## Import

The repo `.venv` (or the image venv `/opt/samdesk`) installs `requirements.txt`.
`SamDesk-Contracts/` is on `PYTHONPATH` via `apply_import_path()`.

Import as:

```python
from samdesk_contracts import (
    FeSpec, BeSpec, frame_pump, SupervisorClient,
    DEFAULT_REDIS_URL, resolve_redis_url,
)
```

## Layout

| Path | Contents |
|------|----------|
| [`samdesk_contracts/`](samdesk_contracts/) | Python package (`samdesk-contracts`), imported from this directory |
| [`samdesk_contracts/node_runtime.py`](samdesk_contracts/node_runtime.py) | `NodeRuntime` — 5s heartbeat + Redis kill switch for every Python BE |
| [`samdesk_contracts/parameters.py`](samdesk_contracts/parameters.py) | Graph parameter names (`parameters.yaml`) and the Redis/env JSON packet |
| [`samdesk_contracts/paths.py`](samdesk_contracts/paths.py) | `resolve_canvas_root()` / `resolve_logs_root()` — Supervisor cwd and worktree `metrics/` follow the running checkout |
| [`samdesk_contracts/log_session.py`](samdesk_contracts/log_session.py) | Supervisor-generation log sessions (`begin_log_session`, `metrics/CURRENT`, `{node}.md`) |
| [`samdesk_contracts/wire/`](samdesk_contracts/wire/) | `cloud`, `factory`, `remote`, `signal`, `work` — canonical payloads with build / parse helpers |
| [`samdesk_contracts/wire/work.py`](samdesk_contracts/wire/work.py) | `WORK:<order_id>` hash + `WORK:<sink_id>` publish (`dispatch_to_connected_sinks`) |
| [`samdesk_contracts/wire/factory.py`](samdesk_contracts/wire/factory.py) | The status vocabulary CloudFactory reports in, and `normalize_status` |
| [`samdesk_contracts/repo.py`](samdesk_contracts/repo.py) | `ensure_clone` / `refresh_clone` for disposable read-only clones |
| [`samdesk_contracts/agent_errors.py`](samdesk_contracts/agent_errors.py) | `AgentStartupError` (never ran, maybe retry) vs `AgentRunError` (ran and failed) |
| [`samdesk_contracts/factory.py`](samdesk_contracts/factory.py) | `AgentFactory` — the launch / poll / cancel surface, plus `RunHandle` / `RunStatus` |
| [`samdesk_contracts/human_gate.py`](samdesk_contracts/human_gate.py) | GitHub REST reads shared by WorkDispatcher, AutoIntegrate, and PRManager (issues, labels, mergeable PRs) |
| [`samdesk_contracts/testing/`](samdesk_contracts/testing/) | `CanvasHarness`, `NodeDriver`, and the fakes (`FakeGh`, `FakeCloudFactory`) — imports nothing from any node |
| [`redis/README.md`](redis/README.md) | Connection defaults, encoding rules, package index |
| [`redis/supervisor.md`](redis/supervisor.md) | Supervisor streams, `RUNNINGNODES` / singleton / alive |

## Modules that speak Redis

| Module | Role |
|--------|------|
| **WorkDispatcher** | Publishes a `WORK:<order_id>` hash and PUBLISHes that key on `WORK:<sink_id>` |
| **AutoIntegrate** | Same WORK dispatch, with `ref` set to the PR branch |
| **PRManager** | Does not speak Redis. Lists open PRs GitHub marks mergeable, pulls the tracked PR into a local Scope, and opens it in the browser, VS Code, or Cursor. A null `mergeable` does not clear a local dismiss, and a failed read is an error rather than an empty list. |
| **Supervisor** (Canvas-owned, `SamDesk-Canvas/supervisor/`) | Consumes `SUPERVISOR:LAUNCHREQUEST` / `SUPERVISOR:KILLREQUEST`; writes `RUNNINGNODES:<unique_id>` + singleton/alive. Bootstrapped by canvas startup via `ensure_supervisor_running()` — not a Catalog node. |
| **SamDesk canvas (`SamDesk-Canvas/`)** | On graph drop/open of a SamDesk FE that also exposes a BE, `XADD`s `SUPERVISOR:LAUNCHREQUEST` with `FeSpec.backend_parameters`. |
| **CloudFactory** | Consumes WORK addressed to its sink, publishes `CLOUDFINISHED`; owns `CLOUDRUN:<agent_id>` |
