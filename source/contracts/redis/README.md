# Redis conventions

SamDesk processes communicate over a shared local Redis. All clients connect via
``REDIS_URL`` (default ``redis://127.0.0.1:6379/0``).

## Databases

| DB | Constant | Holds |
|----|----------|-------|
| 0 | `BUS_DB` | the message bus: every family below except traces. `REDIS_URL` names this DB. |
| 1 | `TRACE_DB` | agent traces and agent logs (`AGENTTRACE`, `AGENTLOG`, `TRACEMETA:*`). Same server as `REDIS_URL`; `trace_redis_url()` rewrites the path to `/1`. |

`DEV_FLUSH_MODE` flushes the live bus DB only, so traces survive. `flush_live_redis` refuses a URL that names db 1. Pytest's `redis_client` fixture flushes a separate server (fenced port `6390`, or an explicit `REDIS_URL` that is not the compose bus) and does not FLUSHDB the live compose Redis.

Three families share the bus database:

1. **Supervisor** (LAUNCHREQUEST / KILLREQUEST / NODEEXIT streams; RUNNINGNODES / singleton / alive / NODEHB hashes) — the Supervisor inside the Engine process and the BE nodes it launches
2. **WORK** (``WORK:<order_id>`` hash + ``WORK:<input_id>`` pub/sub) and **CursorCloudFactory** (CLOUDFINISHED stream; CLOUDRUN hashes) — a WORK cable addresses the input; leftover hashes do not start work
3. **Runner** (`RUNNER:LIFECYCLE`, `RUNNER:CONTROL:<graph>`, `RUNNER:BACKEND`, `RUNNER:DESIGN:<graph>`, `RUNNER:ACTION:<graph>`, `RUNNER:REPLY:<correlation_id>`, `RUNNER:STATE:*`, `RUNNER:EVENT:<graph>`, `RUNNER:ERROR:<graph>`, `RUNNER:HB:<graph>`) — one runner per graph. Nothing writes these keys until a runner process exists. The protocol is [runner.md](runner.md). No Redis ACLs and no persistence are added for it.

## Connection

| Setting | Convention |
|---------|------------|
| Env var | **`REDIS_URL`** (required standard for all clients) |
| Default | `redis://127.0.0.1:6379/0` (`DEFAULT_REDIS_URL` in `samdesk_contracts`) |
| Resolve helper | `resolve_redis_url()` — explicit arg → `REDIS_URL` → default |
| Connect helper | `redis_connect(url)` — `Redis.from_url` on the database named by the URL |

Do **not** hardcode host/port.

**`DEV_FLUSH_MODE`** — debug convenience, default off. `Engine.start_services()` FLUSHDB's the database named by `REDIS_URL` (`flush_live_redis`) **before** the in-process Supervisor starts only when the env var is explicitly truthy (`1` / `true` / `yes` / `on`, case-insensitive). Unset, empty, and `0` / `false` / `no` / `off` do not flush. Enable with `set DEV_FLUSH_MODE=1` (Windows) or `export DEV_FLUSH_MODE=1`. Starting the Supervisor alone does not flush. Ordinary pytest runs fence Redis to `redis://127.0.0.1:6390/0`. `redis_client` flushes that URL, or an explicit `REDIS_URL` that is not the compose bus (`127.0.0.1:6379` / `redis:6379`). It does not fall back to `DEFAULT_REDIS_URL`.

CursorCloudFactory, Issue Selector, `SupervisorClient`, and the Supervisor (inside the Engine process) all read **`REDIS_URL`**. They connect. They do not start Redis. The Canvas container entrypoint (`docker/entrypoint.py`) starts `redis-server` and sets `REDIS_URL=redis://127.0.0.1:6379/0` before the Canvas process. There is no sibling Redis container and no attach-or-provision fallback.

**Bind.** Inside the container, `redis-server` listens on `0.0.0.0:6379` with persistence off, so Docker can forward the published port. Compose publishes that port as `127.0.0.1:6379:6379` only. There is no password, so the network is the boundary: compose puts `canvas` and `redis-insight` on a `bus` network and the internet-facing `server` on a separate `ingress` network, which cannot resolve or reach `canvas:6379`. Anything that can reach that port can `XADD SUPERVISOR:LAUNCHREQUEST`. Clients inside the container use `127.0.0.1`. Host clients use the same URL. URL resolution goes through `Redis.from_url` — do not hardcode host/port.

Selkies stack: [`docs/humans/container.md`](../../docs/humans/container.md).

## Keys

| Package | Redis type | Key / pattern | Doc |
|---------|------------|---------------|-----|
| `RUNNER:LIFECYCLE` | stream | `RUNNER:LIFECYCLE` | [runner.md](runner.md#lifecycle) |
| `RUNNER:CONTROL` | stream | `RUNNER:CONTROL:<graph>` | [runner.md](runner.md#lifecycle) |
| `RUNNER:BACKEND` | stream | `RUNNER:BACKEND` | [runner.md](runner.md#back-end-requests) |
| `RUNNER:DESIGN` | stream | `RUNNER:DESIGN:<graph>` | [runner.md](runner.md#design) |
| `RUNNER:ACTION` | stream | `RUNNER:ACTION:<graph>` | [runner.md](runner.md#actions) |
| `RUNNER:REPLY` | stream | `RUNNER:REPLY:<correlation_id>` | [runner.md](runner.md#request-and-reply) |
| `RUNNER:STATE` | hash | `RUNNER:STATE:<graph>` and `RUNNER:STATE:<graph>:<member_id>` | [runner.md](runner.md#state) |
| `RUNNER:EVENT` | stream | `RUNNER:EVENT:<graph>` | [runner.md](runner.md#events) |
| `RUNNER:ERROR` | stream | `RUNNER:ERROR:<graph>` | [runner.md](runner.md#errors) |
| `RUNNER:HB` | hash (TTL) | `RUNNER:HB:<graph>` | [runner.md](runner.md#heartbeat) |
| `SUPERVISOR:LAUNCHREQUEST` | stream | `SUPERVISOR:LAUNCHREQUEST` | [supervisor.md](supervisor.md#supervisorlaunchrequest) |
| `SUPERVISOR:KILLREQUEST` | stream | `SUPERVISOR:KILLREQUEST` | [supervisor.md](supervisor.md#supervisorkillrequest) |
| `NODEEXIT` | stream | `NODEEXIT` | [supervisor.md](supervisor.md#nodeexit) |
| `RUNNINGNODES` | hash | `RUNNINGNODES:<unique_id>` | [supervisor.md](supervisor.md#runningnodesunique_id) |
| Supervisor singleton | string | `SUPERVISOR:SINGLETON` | [supervisor.md](supervisor.md#supervisorsingleton) |
| Supervisor alive | string (TTL) | `SUPERVISOR:ALIVE` | [supervisor.md](supervisor.md#supervisoralive) |
| `WORK` | hash | `WORK:<order_id>` | `samdesk_contracts.wire.work` |
| `WORK` | pub/sub | `WORK:<input_id>` | `samdesk_contracts.wire.work` |
| `CLOUDFINISHED` | stream | `CLOUDFINISHED` | `samdesk_contracts.wire.cloud` |
| Cloud run | hash | `CLOUDRUN:<agent_id>` | `samdesk_contracts.wire.cloud` |
| `AGENTTRACE` (db 1) | stream | `AGENTTRACE` | [Agent traces](#agent-traces-db-1) |
| `AGENTLOG` (db 1) | stream | `AGENTLOG` | [Agent traces](#agent-traces-db-1) |
| Trace meta (db 1) | hash (TTL) | `TRACEMETA:<agent_id>` | [Agent traces](#agent-traces-db-1) |

## WORK delivery

`dispatch_work` does `HSET WORK:<order_id>`, then `PUBLISH WORK:<input_id>` with `{"key": "WORK:<order_id>"}`. Pub/sub keeps nothing for a subscriber that is not there, so the receiver count that `PUBLISH` returns is the only proof an order was heard.

- **Who publishes.** Issue Selector in WORK_ORDER mode and Merge Resolver each post a hash for Task Stage. Work Stage (`WorkOrderStage`) posts one when REPO, TARGET, and COMMAND are all set and that trio is not the one already delivered: a branch TARGET is `ref`; `#N` or an issue URL sets `issue`, and the instructions name that issue. Task Stage listens on its own channel. With WHEN unconnected it forwards one TASK to the cabled factory on arrival. With WHEN cabled it holds the newest unsent order until the pulse. A pulse that arrives first stays armed (`ARM_SEC`, 2 s) and releases the next order inside that window. One pulse, one TASK. The package field `when` stays `now`. The listener thread owns Task Stage's Redis client; a WHEN on the frame thread only records the release.
- **`WorkUndelivered`** (`samdesk_contracts.wire.work`, a subclass of `WorkUnrouted`) is raised when `PUBLISH` reaches 0 receivers. It carries `order_id`, `input_id`, and `delivered` (order ids of the same dispatch that did reach a listener). `dispatch_to_connected_inputs` tries every cabled input, then raises one aggregate, so a dead factory does not strand the others.
- **The orphan hash is kept.** It is the only record of what was lost, and a hash never starts work by itself (factories launch on a signal or from `CLOUDQUEUE:<input_id>`, never from a scan of `WORK:*`). Deleting it would also hide it from a person inspecting Redis. The sender tells its user "not delivered", so the order is not claimed.
- **TaskStage and Switch** forward with `dispatch_work`. A dead downstream factory raises `WorkUndelivered` inside the forward; the node shows it on its face and in the canvas log (`log_fe_error`), and keeps listening. Their own subscription is re-established with backoff (0.5 s doubling to 8 s) until shutdown; an order published while a node is between connections is refused at its sender, not dropped.
- **Optional field `fixes_pr`** (`FIXES_PR_FIELD`): the number of the pull request a fix order is for. Merge Resolver sets it. A factory that sees it treats the order as a fix on that pull's branch whatever the branch is called, so an open pull whose head is `dev` or `main` does not get a second pull request and `Closes #N`. When it is absent the factory still infers a fix from `ref` (anything except `dev`, `agents`, `master`, `main`). TaskStage and Switch carry unknown WORK fields through unchanged. CursorCloudFactory also copies it onto the `CLOUDRUN` hash as an extra field (`parse_cloudrun` ignores it).
- **Extra `CLOUDRUN` fields (manager state, not wire).** `cancel_pending` (`"1"`), `settle` (`drop`, `fix_url`, `fix_done`) and `settle_url` mark a run whose `cancel` failed. The hash stays live and `poll_runs` retries only the cancel, then finishes what was waiting. A reader that sees `cancel_pending` should treat the run as still billing.
- **`CLOUDQUEUE:<input_id>`** is the only restart path of CursorRemoteFactory: on start it recovers the orders listed there (and only those addressed to its input, with no run and no settled row). It does not scan `WORK:*`.

## Agent traces (db 1)

CursorCloudFactory and CursorRemoteFactory write through `samdesk_contracts.trace.TraceFile`; the Engine's trace-sync thread (`samdesk_engine.trace_sync.TraceSync`) is the file exporter. Any other reader can follow the same streams with its own consumer group or plain `XREAD`.

| Key | Type | Fields | Retention |
|-----|------|--------|-----------|
| `AGENTTRACE` | stream | `agent_id`, `graph`, `issue`, `record` (one JSON trace record: `ts`, `kind`, `agent_id`, …) | `XADD MAXLEN ~ 200000` |
| `AGENTLOG` | stream | `agent_id`, `node` (`SAMDESK_NODE`), `graph`, `issue`, `ts`, `level`, `line` (the session line without the agent suffix) | `XADD MAXLEN ~ 100000` |
| `TRACEMETA:<agent_id>` | hash | `graph`, `issue`, `node` — read by a backend that reattaches after a restart | `EXPIRE` 7 days, refreshed on each open |

`TraceFile` replaces every secret value with `[redacted:NAME]` before anything is published or appended: `write` redacts each string in the record (keys included) and then serializes, so a secret holding a quote, backslash, or newline is still caught; `log` redacts the line before it collapses whitespace. The Engine files what it reads as is.

`agent_id` (the `bc-` id, also on `CLOUDRUN` / `REMOTERUN`) groups one run; `run` records also carry `run_id` and `order_id`. The Engine reads both streams as group `engine-trace-sync`, consumer `engine`, and acknowledges an entry only after it is on disk (at least once). It files them under `metrics/Traces/<graph>/issue-<n>/<agent_id>.jsonl` (records) and `<agent_id>.log` (`<ts> [<level>] <node>: <line>`). While Redis is unreachable a writer appends records to the `.jsonl` itself and retries Redis after 30 s.

## Encoding

- All field values are **strings** (Redis hash/stream convention).
- Clients use `decode_responses=True`.
- Booleans on the wire are `"true"` / `"false"` (see `bool_field` in `samdesk_contracts.wire/_fields.py`).
- Empty string `""` is used for unused optional fields (e.g. `pr_url` on error paths, Supervisor `parameters`).
- A pub/sub order signal is a JSON object of strings (`encode_fields` / `decode_fields`). `FieldInbox.drain` skips a malformed message with a warning (channel, error type, size; never the payload) and returns the rest of the batch.

## Code references

Every package above is defined exactly once, and every writer imports it from
there. A node shipping its own `redis_packets.py` is a bug, not a shortcut:

- `contracts/samdesk_contracts/wire/factory.py` — status vocabulary
- `contracts/samdesk_contracts/wire/work.py` — `WORK` hash + input PUBLISH
- `contracts/samdesk_contracts/wire/cloud.py` — `CLOUDFINISHED`, `CLOUDRUN`
- `contracts/samdesk_contracts/runner/` — runner protocol v1 ([runner.md](runner.md)). Nothing writes those keys yet

Supervisor keys/streams (Canvas-owned BE):

- `contracts/samdesk_contracts/supervisor_client.py` — stream names, `RUNNINGNODES`, `SupervisorClient`
- `contracts/samdesk_contracts/node_runtime.py` — `NODEHB`, `NODE:SHUTDOWN`
- `contracts/samdesk_contracts/trace.py` — `AGENTTRACE`, `AGENTLOG`, `TRACEMETA` (db 1)
- `canvas/supervisor/` — the BE that consumes the supervisor streams
