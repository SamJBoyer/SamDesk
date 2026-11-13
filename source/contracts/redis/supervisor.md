# Supervisor Redis packages

Supervisor is **Canvas infrastructure**, not a `SamDesk.nodes` Catalog entry. It lives under `canvas/supervisor/`:

- **BE:** `python -m samdesk_supervisor` (started on canvas launch by `Engine.start_services()` via `samdesk_contracts.ensure_supervisor_running()`)
- **FE:** the SamDesk Engine's right panel, collapsible (Nodes / Logs tabs): `supervisor.panel.SupervisorPanel`

Supervisor uses Redis for:

1. **Streams** launch / kill / exit control plane
2. **RUNNINGNODES** instance registry hashes
3. **Singleton** lock so only one Supervisor BE can run
4. **Alive** heartbeat key
5. **Per-node session files** under worktree `metrics/{session}/` (not Redis)

Node backends are discovered from `nodes/**/pyproject.toml` (`SamDesk.nodes`
manifest) via `get_be_spec()` → `BeSpec` (argv + optional cwd). Installed
entry points fill names the tree does not declare. There are no YAML
manifests. Launch `parameters` are a JSON object of the graph kvps the FE asked this BE to
start with, or `""` when the node declared none. The BE reads them back with
`samdesk_contracts.parameters_from_env()` (`SAMDESK_PARAMETERS`).

Each BE installs `samdesk_contracts.NodeRuntime`, which writes `NODEHB:<unique_id>`
every 5s (`pid`, `status`, `node`) and exits if `NODE:SHUTDOWN` or
`NODE:SHUTDOWN:<unique_id>` is `1`, or if Redis is unreachable. A present
`NODEHB` hash is the running-node signal (Redis TTL); OS pid checks are only
used during the post-launch grace window. Dead hashes are deleted, not shown
as exited. The operator panel lists **running nodes** only.

This family is independent of CursorCloudFactory pipeline streams, but shares the same
Redis server via **`REDIS_URL`**.

There is **no** request/response ack path. Producers `XADD` and move on;
clients observe `RUNNINGNODES:<unique_id>` (or process state) if they need
confirmation. Log **bytes** live in files; Redis carries metadata and exit events
only.

Constants live in `samdesk_contracts.supervisor_client`:
`DEFAULT_REDIS_URL`, `resolve_redis_url()`,
`SUPERVISOR_SINGLETON_KEY`, `SUPERVISOR_ALIVE_KEY`.

---

Launch contract for BE nodes:

```text
subprocess.Popen(
  BeSpec.argv,
  cwd=BeSpec.cwd,
  stdout=log_file,
  stderr=STDOUT,
  env={…, SAMDESK_UNIQUE_ID, SAMDESK_NODE, SAMDESK_LOG_PATH, SAMDESK_PARAMETERS},
)
```

Each launch gets a global `unique_id` (UUID4). A BE is a singleton per
`(node_endpoint, MEMBER_ID)`: the canvas launches one BE per graph member and
puts that member's id in `parameters`. A `LAUNCHREQUEST` for a pair that is
already running keeps the existing process. Two members of one type run two
processes, each listening on its own `WORK:<MEMBER_ID>`. A launch with no
`MEMBER_ID` (the Supervisor panel's send) is a singleton per endpoint.
Deleting a member kills its own BE. Session transcripts stay one file per
node endpoint; the banners carry `unique_id`.

Log path convention: `<worktree>/output/logs/<session>/<node_endpoint>.md`
resolved from `SAMDESK_LOGS_DIR` (the live session folder), else
`metrics/CURRENT`, with `metrics/` itself from `SAMDESK_LOGS_ROOT` or the parent of
`SAMDESK_SOURCE_ROOT`. Session identity is a Supervisor generation — canvas
open does not rotate or move files.
Supervisor BE self-log: `<worktree>/metrics/<session>/supervisor.md`.
Canvas process: `<worktree>/metrics/<session>/canvas.md`.
Frame-rate lines go to `<worktree>/metrics/perf/fps.log`, not into those files.

---

## Bootstrap

Canvas startup (`canvas/samdesk_canvas/main.py`) FLUSHDB's the database named by
`REDIS_URL` only when `DEV_FLUSH_MODE` is explicitly on (`1` / `true` / `yes` / `on`;
default off — unset and `0` / `false` / `no` / `off` do not flush),
then calls `samdesk_contracts.ensure_supervisor_running()`, which runs
`python -m samdesk_supervisor` from `canvas/` and waits for
`SUPERVISOR:ALIVE` (default timeout 12s). Flush first so the new
supervisor recreates consumer groups, `SUPERVISOR:ALIVE`, and
`SUPERVISOR:SINGLETON` on empty DBs. `python -m samdesk_supervisor` alone does not
flush. The BE is **not** launched via `SUPERVISOR:LAUNCHREQUEST` and is
**not** a Catalog / FeSpec drop.

The Canvas container starts `redis-server` before the Canvas process
(`docker/entrypoint.py`, `start_redis`) and sets `REDIS_URL` to
`redis://127.0.0.1:6379/0`. The Supervisor BE only connects
(`canvas/supervisor/redis_bus.py`, `connect_handles`). It does not
start Redis, and there is no second server to fall back to.

---

## SUPERVISOR:LAUNCHREQUEST

| Property | Value |
|----------|-------|
| Type | Stream |
| Key | `SUPERVISOR:LAUNCHREQUEST` |
| Consumer group | `supervisor` |
| Primary consumer | Supervisor BE (`python -m samdesk_supervisor`) |
| Producers | Supervisor panel, SamDesk canvas (FE drop with BE), manual `XADD` |

### Fields

| Field | Required | Notes |
|-------|----------|-------|
| `node_endpoint` | yes | `BeSpec.name` from `SamDesk.nodes` discovery |
| `parameters` | yes | JSON object of graph kvps (`FeSpec.backend_parameters`), or `""` |

### On consume

1. If this `node_endpoint` already has a live process (in-memory registry, or a `RUNNINGNODES` hash that still heartbeats), keep that `unique_id` and stop. Kills in the same read are applied before launches, so a graph switch can replace the process.
2. Assign `unique_id` (UUID4)
3. Resolve `node_endpoint` via `discover_backends()` / `get_backend`
4. Open `metrics/{session}/{node_endpoint}.md` (append); `Popen` with stdout/stderr redirected and `SAMDESK_*` env
5. `HSET RUNNINGNODES:<unique_id>` with identity, PID, `status=running`, `log_path`, `launched_at`

### Example

```text
XADD SUPERVISOR:LAUNCHREQUEST * node_endpoint CursorCloudFactory parameters ""
```

---

## SUPERVISOR:KILLREQUEST

| Property | Value |
|----------|-------|
| Type | Stream |
| Key | `SUPERVISOR:KILLREQUEST` |
| Consumer group | `supervisor` |
| Primary consumer | Supervisor BE |
| Producers | Supervisor panel, tools, manual `XADD` |

### Fields

| Field | Required | Notes |
|-------|----------|-------|
| `node_endpoint` | yes | Must match the running instance |
| `unique_id` | yes | Targets one `RUNNINGNODES:<unique_id>` entry |

### On consume

1. Look up managed process by `unique_id` (or Redis-only stale/exited hash)
2. Verify `node_endpoint` matches
3. Graceful → force shutdown if still alive
4. `DEL RUNNINGNODES:<unique_id>` (log file is left on disk)

### Example

```text
XADD SUPERVISOR:KILLREQUEST * node_endpoint CursorCloudFactory unique_id 3f2a9c1e-…
```

---

## RUNNINGNODES:\<unique_id\>

| Property | Value |
|----------|-------|
| Type | Hash |
| Key | `RUNNINGNODES:<unique_id>` |
| Writer | Supervisor BE on launch and on reaped exit |
| Readers | Supervisor panel (running list), operators |

### Fields

| Field | Notes |
|-------|-------|
| `node_endpoint` | `BeSpec.name` |
| `unique_id` | Same as key suffix |
| `parameters` | Launch parameters (JSON object, or `""`) |
| `PID` | OS process id as a string |
| `status` | `running` or `exited` |
| `log_path` | Absolute path to the instance log file |
| `launched_at` | ISO-8601 UTC timestamp |
| `exit_code` | Process exit code as string; empty while `running` |
| `exited_at` | ISO-8601 UTC timestamp; empty while `running` |

Natural process death publishes `NODEEXIT` and **deletes** the hash. Dead
procs are not tracked. A Supervisor restart also sweeps Redis for hashes with
no `NODEHB` and outside the launch grace window.

### Example

```text
HSET RUNNINGNODES:3f2a9c1e-… node_endpoint CursorCloudFactory unique_id 3f2a9c1e-…
  parameters "" PID 12345 status running
  log_path C:/…/metrics/2026-08-17T20-55-03Z/CursorCloudFactory.md
  launched_at 2026-08-06T20:00:00+00:00 exit_code "" exited_at ""
```

---

## NODEEXIT

| Property | Value |
|----------|-------|
| Type | Stream |
| Key | `NODEEXIT` |
| Writer | Supervisor BE reaper (natural exit only) |
| Readers | Operators / future attach points (alerts, auto-restart) |

Metadata only — **never** log line bodies.

### Fields

| Field | Required | Notes |
|-------|----------|-------|
| `unique_id` | yes | |
| `node_endpoint` | yes | |
| `exit_code` | yes | Integer as string |
| `log_path` | yes | Absolute path |
| `exited_at` | yes | ISO-8601 UTC |

### Example

```text
XADD NODEEXIT * unique_id 3f2a9c1e-… node_endpoint CursorCloudFactory
  exit_code 1 log_path C:/…/metrics/2026-08-17T20-55-03Z/CursorCloudFactory.md
  exited_at 2026-08-06T20:01:00+00:00
```

---

## SUPERVISOR:SINGLETON

| Property | Value |
|----------|-------|
| Type | String |
| Key | `SUPERVISOR:SINGLETON` (`SUPERVISOR_SINGLETON_KEY`) |
| Value | Owner token (typically Supervisor BE PID as string) |

Acquired when the Supervisor BE starts; a second BE exits if the lock is already held.
Released on clean shutdown.

---

## SUPERVISOR:ALIVE

| Property | Value |
|----------|-------|
| Type | String |
| Key | `SUPERVISOR:ALIVE` (`SUPERVISOR_ALIVE_KEY`) |
| Value | `"1"` |
| TTL | 5 seconds (refreshed by Supervisor BE heartbeat) |

Presence of the key means the Supervisor BE process is reachable. Cleared on
shutdown. `ensure_supervisor_running()` / `SupervisorClient.backend_ok()` observe
this key.

---

## Connection

| Setting | Convention |
|---------|------------|
| Connection | **`REDIS_URL`** (default `redis://127.0.0.1:6379/0`) |
| Server | Canvas entrypoint starts `redis-server` in the same container and sets `REDIS_URL` |

See `docker/entrypoint.py` and `canvas/supervisor/redis_bus.py`.
`SupervisorClient` and `ensure_supervisor_running()` also honor `REDIS_URL`.

