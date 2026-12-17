# Supervisor Redis packages

Supervisor is **Engine infrastructure**, not a `SamDesk.nodes` Catalog entry. It is a subsystem of the Engine process, in `engine/samdesk_engine/supervisor/`:

- **Supervisor:** `samdesk_engine.supervisor.Supervisor`, started by `Engine.start_services()` and stopped by `Engine.shutdown()`. It runs on its own threads (stream reader, lock heartbeat, exit reaper), never the Dear PyGui frame thread, and imports neither Dear PyGui nor the canvas. There is no separate Supervisor process and no `python -m` entry point.
- **Panel:** the SamDesk Engine's right panel, collapsible (Nodes / Logs tabs): `samdesk_canvas.panels.supervisor.SupervisorPanel`. It talks to the Supervisor over Redis like any client; its "start be" and "send" buttons call `Engine.ensure_supervisor()` on an `offload` worker, never the frame thread ("send" then queues its `LAUNCHREQUEST` from the same worker).

Back-ends are still real OS child processes. They do not outlive the Engine: shutdown stops every back-end this Engine launched. SIGTERM (`docker compose down`) only sets a flag (`Engine.request_stop()`, installed by `install_signal_handlers()` on the main thread); the frame loop leaves at the next `step()` and `shutdown()` runs on the frame thread. In the container, tini signals only `docker/entrypoint.py`, which passes SIGTERM to the canvas alone (Redis, Xvfb, and Selkies stay up) and kills it after 25 s; compose's `stop_grace_period` is 30 s. `Engine.shutdown()` calls `stop_services()` in a `finally`, so an earlier shutdown step that raises does not skip it, and an `atexit` hook calls it if the process exits without reaching `shutdown()`. `stop_services()` also sets a closing flag: a `ensure_supervisor()` still running on a worker stops what it started instead of taking the lock again. A stop takes the back-end's whole process tree, even children of a back-end that already exited: on Windows each back-end is started suspended and assigned to its own kill-on-close Job Object before it runs (closing the job, including the Engine dying, also stops the tree); on POSIX each back-end leads its own process group (`start_new_session`) and the signals go to the group. An Engine that died uncleanly leaves its back-ends and keys behind; the next Engine clears them when it takes the lock (see [Start-up cleanup](#start-up-cleanup)). Nothing is adopted; the graph launches fresh back-ends.

Supervisor uses Redis for:

1. **Streams** launch / kill / exit control plane
2. **RUNNINGNODES** instance registry hashes
3. **Singleton** lock so only one Engine per Redis supervises
4. **Alive** heartbeat key
5. **Per-node session files** under worktree `output/logs/{session}/` (not Redis)
6. **Graph runners**: `RUNNER:LIFECYCLE` and `RUNNER:BACKEND` served, `RUNNER:CONTROL:<graph>` and `RUNNER:GRAPHS` written (see [Graph runners](#graph-runners) and [runner.md](runner.md))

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

`request_shutdown` writes the flag with a 60 s TTL (`SHUTDOWN_FLAG_TTL_SEC`,
twelve heartbeat checks), so a running node sees it in time and a flag for a
node that is gone does not stay in Redis. The flag is also deleted early: by
`NodeRuntime.stop()` (with the node's `NODEHB`), by the Supervisor once a
kill or `kill_all` has confirmed the process gone, and by the reaper on a
natural exit. A flag the Supervisor cannot follow up on (start-up cleanup,
an untracked hash, another host's node) lives out its TTL.

This family is independent of CursorCloudFactory pipeline streams, but shares the same
Redis server via **`REDIS_URL`**.

There is **no** request/response ack path for `LAUNCHREQUEST` / `KILLREQUEST` (the runner streams have one: [runner.md](runner.md#request-and-reply)). Producers `XADD` and move on;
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
`output/logs/CURRENT`, with `output/` itself from `SAMDESK_LOGS_ROOT` or the
parent of `SAMDESK_SOURCE_ROOT`. A session is one Engine start: each start
writes a new folder and points `CURRENT` at it. Files are not moved.
Supervisor lines (logger `samdesk.supervisor`): `<worktree>/output/logs/<session>/supervisor.md`.
Every other Engine-process line: `<worktree>/output/logs/<session>/canvas.md`.
Frame-rate lines go to `<worktree>/output/perf/fps.log`, not into those files.

---

## Bootstrap

Canvas startup (`canvas/samdesk_canvas/main.py`) calls `Engine.start_services()`
before the graph loads. That begins the log session, FLUSHDB's the database
named by `REDIS_URL` only when `DEV_FLUSH_MODE` is explicitly on (`1` / `true` /
`yes` / `on`; default off), then calls `Supervisor.start()`
(`engine/samdesk_engine/services.py`). `start()` is quick and does not wait on a
process: it connects, takes the lock (writing `SUPERVISOR:ALIVE` in the same
Lua call), sweeps stale keys, and starts its threads. A `LAUNCHREQUEST` the
board sends before the consumer reads its first entry waits in the stream.
Starting the Supervisor alone does not flush. The Supervisor is **not**
launched via `SUPERVISOR:LAUNCHREQUEST` and is **not** a Catalog / FeSpec drop.

The Canvas container starts `redis-server` before the Canvas process
(`docker/entrypoint.py`, `start_redis`) and sets `REDIS_URL` to
`redis://127.0.0.1:6379/0`. The Supervisor only connects
(`engine/samdesk_engine/supervisor/redis_bus.py`, `connect_handles`). It does not
start Redis, and there is no second server to fall back to.

### Two Engines, one Redis

A desktop canvas and the container canvas can both point at `127.0.0.1:6379`.
Only the one holding `SUPERVISOR:SINGLETON` supervises. The other logs
`Supervisor lock is held by <token> ...` to `supervisor.md`, stays in
`standby`, and still runs its UI; its board's launches are served by the
holder. Its Supervisor panel's "start be" retries the lock (for example after
the holder closed). Standby touches neither the lock nor ALIVE.

### Start-up cleanup

Holding the lock means no other Supervisor is alive on this Redis, so every
`RUNNINGNODES:*` hash and `NODEHB:*` heartbeat belongs to a dead Engine
(`engine/samdesk_engine/supervisor/cleanup.py`):

1. Before `start()` returns: for each such `unique_id`, `SET NODE:SHUTDOWN:<unique_id> 1 EX 60`, then delete its `RUNNINGNODES` hash and `NODEHB` key. The board's launch check at graph load therefore does not see the dead generation as running.
2. On the stream thread, before the first read: for each swept node whose hash names this host (`host`) and whose heartbeat reported a pid that is still alive, wait up to 6 s for it to obey the flag, then kill that pid's tree. A record from another host is only flagged, never killed by pid.
3. Graph runners (`cleanup.sweep_runner_keys`), in the same two halves: before `start()` returns, every `RUNNER:HB:*`, `RUNNER:STATE:*`, `RUNNER:MEMBER:*` and `RUNNER:GRAPHS` is deleted; then, on the stream thread, a runner whose heartbeat named this host and a pid that is still alive is killed at once (a runner has no shutdown flag). Only after that does the running set boot. Request streams are left alone: their entries expire by deadline.

A lock whose token names a dead pid on this host is taken over at once
(compare-and-set). A lock from another host is left to expire on its 10 s TTL.

---

## Graph runners

The Supervisor's second process type (#497), keyed by graph name; back-ends stay keyed by `(node_endpoint, MEMBER_ID)`. The wire protocol is [runner.md](runner.md); this is what the Supervisor does with it (`engine/samdesk_engine/supervisor/runners.py`, `runner_server.py`, `running_set.py`). `LAUNCHREQUEST` / `KILLREQUEST` remain available for existing direct Supervisor clients. Graph runners use `RUNNER:BACKEND`.

- **Spawn.** `python -m samdesk_runtime.runner --graph <graph>` (`Supervisor(runner_command=...)` replaces it in tests), cwd `source/`, through the same `process_registry.launch_process` as a back-end: its own Job Object (Windows) or process group (POSIX), stdout and stderr appended to `output/logs/<session>/runner-<graph>.md` with launch and exit banners. Env: the Engine's, plus `SAMDESK_RUNNER_ID` (fresh `uuid4().hex` per process), `SAMDESK_GRAPH`, `REDIS_URL`, `SAMDESK_LOG_PATH`, `SAMDESK_GRAPHS_ROOT`.
- **Threads.** `samdesk-supervisor-lifecycle` boots the running set once the start-up cleanup is done, then serves `RUNNER:LIFECYCLE`. `samdesk-supervisor-backend` serves `RUNNER:BACKEND` (its own thread: a lifecycle `reload` waits for the runner, which re-`ensure`s its back-ends meanwhile). `samdesk-supervisor-runners` watches the runners every 0.5 s. Both streams are read as group `supervisor`, pending entries first; each request gets one reply on `RUNNER:REPLY:<id>` (`EXPIRE 60`) and is acknowledged. A request read after its deadline (entry id time + `timeout_ms`, against Redis `TIME`) is answered `expired` and not run.
- **Running set.** `graphs/RUNNING` (beside the graph files; `SAMDESK_GRAPHS_ROOT` moves both, `SAMDESK_RUNNING_FILE` the file alone): one graph name per line, written atomically, gitignored. Lifecycle `start` adds, `stop` removes; nothing else changes it. At boot it is read, mirrored to `RUNNER:GRAPHS`, and each graph is started; a graph whose file is missing is `failed` at once. Engine shutdown stops every runner and deletes `RUNNER:GRAPHS` but keeps the file, so the next boot starts the same graphs.
- **Back-ends.** `ensure` goes through `ExecutionEngine.ensure`, the code `LAUNCHREQUEST` uses (same singleton, env, `SAMDESK_PARAMETERS`, log file, `RUNNINGNODES` hash). The Supervisor remembers which graph asked for which `(member_id, endpoint)`; `conflict` when another graph holds a live back-end for that member id. A back-end the canvas launched with `LAUNCHREQUEST` is not owned by any graph, so an `ensure` for the same pair adopts it. Lifecycle `stop` stops the graph's back-ends; a runner crash or reload keeps them; Engine shutdown stops all of them.
- **Crashes.** Process exit, or a live process without its heartbeat 15 s after the spawn (hung): the tree is killed, the dead runner's `RUNNER:HB` deleted, its `RUNNER:STATE` and member hashes kept for the next runner's `restore`. Restart after 1, 2, 4, 8, 16 s (at most 30 s); a runner that ran 60 s counts as the first crash again. After 5 restarts the next crash gives up: status `failed` (a `status` event on `RUNNER:EVENTS:<graph>` and `status=failed` on `RUNNER:STATE:<graph>` if present), the graph stays in the running set, its back-ends are kept, and a lifecycle `start` retries. Redis errors alone never count as a missing heartbeat.
- **Status.** `Supervisor.runner_status()` (and the MCP tool `supervisor_status`, field `runners`): graph, status (`starting` / `running` / `reloading` / `stopping` from the runner's heartbeat, `restarting` while backing off, `failed`), runner id, pid, alive, uptime, heartbeat age, restarts, crashes, last detail, log path, and member back-ends (member, endpoint, `unique_id`, alive). An Engine on standby reports what `RUNNER:GRAPHS` and the heartbeats show, without uptime or back-ends.
- **Lock loss.** Another Engine took the lock: runner trees are killed and nothing is written to `RUNNER:*` (the new holder owns those keys now).

On Windows a venv's `python.exe` is a launcher whose child is the interpreter, so the pid in a runner's heartbeat can differ from the pid the Supervisor spawned; both are in the runner's Job Object.

---

## SUPERVISOR:LAUNCHREQUEST

| Property | Value |
|----------|-------|
| Type | Stream |
| Key | `SUPERVISOR:LAUNCHREQUEST` |
| Consumer group | `supervisor` |
| Primary consumer | Supervisor in the Engine process that holds the lock |
| Producers | Supervisor panel, SamDesk canvas (FE drop with BE), manual `XADD` |

### Fields

| Field | Required | Notes |
|-------|----------|-------|
| `node_endpoint` | yes | `BeSpec.name` from `SamDesk.nodes` discovery |
| `parameters` | yes | JSON object of graph kvps (`FeSpec.backend_parameters`), or `""` |

### On consume

1. If this `(node_endpoint, MEMBER_ID)` already has a live process that this Engine launched (the in-memory registry; a hash from an earlier Engine never counts), keep that `unique_id` and stop. Kills in the same read are applied before launches, so a graph switch can replace the process.
2. Assign `unique_id` (UUID4)
3. Resolve `node_endpoint` via `discover_backends()` / `get_backend`
4. Open `output/logs/{session}/{node_endpoint}.md` (append); `Popen` with stdout/stderr redirected and `SAMDESK_*` env
5. `HSET RUNNINGNODES:<unique_id>` with identity, PID, `status=running`, `log_path`, `launched_at`, `host`, `supervisor`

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
| Primary consumer | Supervisor in the Engine process that holds the lock |
| Producers | Supervisor panel, tools, manual `XADD` |

### Fields

| Field | Required | Notes |
|-------|----------|-------|
| `node_endpoint` | yes | Must match the running instance |
| `unique_id` | yes | Targets one `RUNNINGNODES:<unique_id>` entry |

### On consume

1. Look up managed process by `unique_id` (or Redis-only stale/exited hash)
2. Verify `node_endpoint` matches
3. `SET NODE:SHUTDOWN:<unique_id> 1 EX 60`, then graceful → force shutdown of the process tree if still alive
4. `DEL RUNNINGNODES:<unique_id>` (log file is left on disk), and `DEL NODE:SHUTDOWN:<unique_id>` once the process is gone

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
| Writer | Supervisor on launch and on reaped exit |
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
| `host` | Hostname of the Engine that launched it; start-up cleanup kills by pid only on this host |
| `supervisor` | Lock token (`<host>:<pid>:<nonce>`) of the Supervisor that launched it |

Natural process death publishes `NODEEXIT` and **deletes** the hash. Dead
procs are not tracked. The reaper also drops hashes with no `NODEHB` past the
launch grace window. Engine shutdown deletes the hashes of every back-end it
stops; start-up cleanup deletes whatever a dead Engine left.

### Example

```text
HSET RUNNINGNODES:3f2a9c1e-… node_endpoint CursorCloudFactory unique_id 3f2a9c1e-…
  parameters "" PID 12345 status running
  log_path C:/…/output/logs/2026-08-17T20-55-03Z/CursorCloudFactory.md
  launched_at 2026-08-06T20:00:00+00:00 exit_code "" exited_at ""
  host samdesk-canvas supervisor samdesk-canvas:41:9f2c11ab
```

---

## NODEEXIT

| Property | Value |
|----------|-------|
| Type | Stream |
| Key | `NODEEXIT` |
| Writer | Supervisor reaper (natural exit only) |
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
  exit_code 1 log_path C:/…/output/logs/2026-08-17T20-55-03Z/CursorCloudFactory.md
  exited_at 2026-08-06T20:01:00+00:00
```

---

## SUPERVISOR:SINGLETON

| Property | Value |
|----------|-------|
| Type | String |
| Key | `SUPERVISOR:SINGLETON` (`SUPERVISOR_SINGLETON_KEY`) |
| Value | Owner token `<host>:<pid>:<nonce>` of the Engine process that supervises |
| TTL | 10 seconds (refreshed every 2.5 s by the Supervisor heartbeat) |

Taken by `Supervisor.start()` with `SET NX` (one Lua call that also writes
`SUPERVISOR:ALIVE`). A second Engine finds it held and stands by. A token whose
pid is dead on this host is taken over with compare-and-set. Refresh and
release compare the token first, so an Engine never extends or deletes a lock
another Engine holds. Released on `Engine.shutdown()`.

The heartbeat (`redis_bus.heartbeat_lock`, one Lua call) has three outcomes:

- The lock still holds this Engine's token: both keys are extended.
- The lock is absent (it expired during a Redis outage longer than the TTL, laptop sleep, or a debugger pause, and nobody took it): the same token takes it back and `SUPERVISOR:ALIVE` is rewritten in the same call. The back-ends keep running, no start-up cleanup runs, and `supervisor.md` gets a warning (`... had expired with no other owner ...`).
- Another token holds it: a real takeover. This Engine stops consuming, stops its own back-ends, goes to `lost`, and logs `Lost the Supervisor lock: another Engine holds it (<token>)`.

A heartbeat that cannot reach Redis is not a loss: it logs once and retries every 2.5 s. When Redis answers again the outcomes above apply.

---

## SUPERVISOR:ALIVE

| Property | Value |
|----------|-------|
| Type | String |
| Key | `SUPERVISOR:ALIVE` (`SUPERVISOR_ALIVE_KEY`) |
| Value | The lock holder's owner token (same as `SUPERVISOR:SINGLETON`) |
| TTL | 5 seconds (refreshed with the lock) |

Presence of the key means some Engine on this Redis is supervising. Deleted on
shutdown only if it still holds that Engine's token. `SupervisorClient.backend_ok()`
(the panel's backend lamp, the board's launch check) observes this key.

---

## Connection

| Setting | Convention |
|---------|------------|
| Connection | **`REDIS_URL`** (default `redis://127.0.0.1:6379/0`) |
| Server | Canvas entrypoint starts `redis-server` in the same container and sets `REDIS_URL` |

See `docker/entrypoint.py` and `engine/samdesk_engine/supervisor/redis_bus.py`.
`SupervisorClient` also honors `REDIS_URL`.

