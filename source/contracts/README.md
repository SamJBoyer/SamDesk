# Contracts

Central registry of SamDesk cross-module contracts:

1. **Python package `samdesk-contracts`** — shared library (`FeSpec` / `BeSpec`, node discovery, Supervisor Redis client, Dear PyGui frame pump). Imported from `contracts/` on `PYTHONPATH`.
2. **Wire modules** (`samdesk_contracts/wire/`) — one canonical definition per stream, with build and parse helpers, imported by both halves of a node. New streams belong here. A node must never ship its own copy.
3. **Redis docs** (`redis/`) — expected Redis package layouts and IPC conventions.
4. **Test harness** (`../canvas/samdesk_canvas/testing/`) — drives a real canvas in-process so integration tests can cross GUI and stream seams. See [`docs/robots/ROBOTS.md`](../../docs/robots/ROBOTS.md) (Tests).

## Cable values

DATA cables carry one flat `dict[str, str]`. WHEN is the only event and carries nothing. Producers hold the current dict. Consumers read it on a WHEN, or when painting. A seated cable is supplied: `unplugged` is no cable, `empty` is `{}` or a missing required key. The rule, the work-order keys, and the tickets are [`docs/policies/cable-value.md`](../../docs/policies/cable-value.md).

`samdesk_contracts/cable_value.py`:

| Call | Behavior |
|---|---|
| `check(value) -> dict[str, str]` | Raises when the value is not a flat object of strings |
| `encode(value) -> str` / `decode(text) -> dict[str, str]` | JSON round-trip of that object |
| `merge(*values) -> dict[str, str]` | Raises `CableCollision(key)` when a key repeats |

`CableGraph.write` refuses a value `check` rejects and logs the producer pin. `read` returns the stored dict. A worker thread reads the snapshot published with each write and each link change. `broadcast_repo`, `broadcast_target`, `broadcast_command`, and `broadcast_issue` write those dicts. A JSON cable is the same kind of dict: `delivery`, `action`, `number`, `title`, `merged`, and `packet_path`.

## Import

The repo `.venv` (or the image venv `/opt/samdesk`) installs `requirements.txt`.
`contracts/` is on `PYTHONPATH` via `apply_import_path()`.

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
| [`samdesk_contracts/paths.py`](samdesk_contracts/paths.py) | `resolve_source_root()` / `resolve_logs_root()` — the source tree and worktree `output/` follow the running checkout. Session transcripts are `output/logs` |
| [`samdesk_contracts/log_session.py`](samdesk_contracts/log_session.py) | One log session per Engine start (`begin_log_session`, `output/logs/CURRENT`, `{node}.md`) |
| [`samdesk_contracts/wire/`](samdesk_contracts/wire/) | `cloud`, `factory`, `remote`, `signal`, `work` — canonical payloads with build / parse helpers |
| [`samdesk_contracts/wire/work.py`](samdesk_contracts/wire/work.py) | `WORK:<order_id>` hash + `WORK:<input_id>` publish; `dispatch_to_inputs` stamps and sends one order per addressed input on the runner's headless bus |
| [`samdesk_contracts/wire/factory.py`](samdesk_contracts/wire/factory.py) | The status vocabulary CursorCloudFactory reports in, and `normalize_status` |
| [`samdesk_contracts/repo.py`](samdesk_contracts/repo.py) | `ensure_clone` / `refresh_clone` for disposable read-only clones |
| [`samdesk_contracts/agent_errors.py`](samdesk_contracts/agent_errors.py) | `AgentStartupError` (never ran, maybe retry) vs `AgentRunError` (ran and failed) |
| [`samdesk_contracts/factory.py`](samdesk_contracts/factory.py) | `AgentFactory` — the launch / poll / cancel surface, plus `RunHandle` / `RunStatus` |
| [`samdesk_contracts/human_gate.py`](samdesk_contracts/human_gate.py) | GitHub REST reads shared by Issue Selector and Merge Resolver (issues, labels, mergeable PRs) |
| [`../canvas/samdesk_canvas/testing/`](../canvas/samdesk_canvas/testing/) | `CanvasHarness`, `NodeDriver`, and the fakes (`FakeGh`, `FakeCloudFactory`) — imports nothing from any node |
| [`redis/README.md`](redis/README.md) | Connection defaults, encoding rules, package index |
| [`redis/supervisor.md`](redis/supervisor.md) | Supervisor streams, `RUNNINGNODES` / singleton / alive |
| [`redis/runner.md`](redis/runner.md) | Graph runner protocol v1 (design record): lifecycle, back-end, control, design and action streams, snapshots, events, heartbeat, the node-model contract, cable kinds on the headless bus |
| [`samdesk_contracts/runner/`](samdesk_contracts/runner/) | `protocol` (builders, parsers, validation), `model` (`NodeModel`), `kinds` (the one list of cable kinds) |

## Modules that speak Redis

| Module | Role |
|--------|------|
| **Issue Selector** | In WORK_ORDER mode, publishes a `WORK:<order_id>` hash and PUBLISHes that key on `WORK:<input_id>`. TARGET mode broadcasts `#N`. COMMAND mode broadcasts the issue text. A press that sends then fires WHEN. |
| **Merge Resolver** | Same WORK dispatch, with `ref` set to the PR branch |
| **Work Stage** (`WorkOrderStage`) | Publishes one WORK hash when REPO, TARGET, and COMMAND are all present and that trio is new. A branch TARGET is `ref`. A TARGET of `#N` or an issue URL is `issue`, and the instructions name it. |
| **Task Stage** | Listens on its WORK channel. With WHEN unconnected, forwards one TASK to the cabled factory on arrival. With WHEN cabled, holds the newest unsent order until the pulse, or releases the next order that arrives inside the armed window. One pulse, one TASK. |
| **Supervisor** (`engine/samdesk_engine/supervisor/`) | Runs inside the Engine process on its own threads. Consumes `SUPERVISOR:LAUNCHREQUEST` / `SUPERVISOR:KILLREQUEST`; writes `RUNNINGNODES:<unique_id>` + singleton/alive. Started by `Engine.start_services()`, stopped (with every back-end it launched) by `Engine.shutdown()` — not a Catalog node. |
| **SamDesk canvas (`canvas/`)** | Views the selected runner's snapshots and events. Sends design and action requests to the runner and lifecycle requests to the Supervisor. |
| **CursorCloudFactory** | Consumes WORK addressed to its input, publishes `CLOUDFINISHED`; owns `CLOUDRUN:<agent_id>` |
