# Redis conventions

SamDesk processes communicate over a shared local Redis. All clients connect via
``REDIS_URL`` (default ``redis://127.0.0.1:6379/0``).

## Databases

| DB | Constant | Holds |
|----|----------|-------|
| 0 | `BUS_DB` | the message bus: every family below except traces. `REDIS_URL` names this DB. |
| 1 | `TRACE_DB` | agent traces and agent logs (`AGENTTRACE`, `AGENTLOG`, `TRACEMETA:*`). Same server as `REDIS_URL`; `trace_redis_url()` rewrites the path to `/1`. |

`DEV_FLUSH_MODE` flushes the live bus DB only, so traces survive. `flush_live_redis` refuses a URL that names db 1. Pytest's `redis_client` fixture flushes a separate server (fenced port `6390`, or an explicit `REDIS_URL` that is not the compose bus) and does not FLUSHDB the live compose Redis.

Two families share the bus database:

1. **Supervisor** (LAUNCHREQUEST / KILLREQUEST / NODEEXIT streams; RUNNINGNODES / singleton / alive / NODEHB hashes) — Canvas-owned Supervisor BE and launched BE nodes
2. **WORK** (``WORK:<order_id>`` hash + ``WORK:<sink_id>`` pub/sub) and **CloudFactory** (CLOUDFINISHED stream; CLOUDRUN hashes) — a WORK cable addresses the sink; leftover hashes do not start work

## Connection

| Setting | Convention |
|---------|------------|
| Env var | **`REDIS_URL`** (required standard for all clients) |
| Default | `redis://127.0.0.1:6379/0` (`DEFAULT_REDIS_URL` in `samdesk_contracts`) |
| Resolve helper | `resolve_redis_url()` — explicit arg → `REDIS_URL` → default |
| Connect helper | `redis_connect(url)` — `Redis.from_url` on the database named by the URL |

Do **not** hardcode host/port.

**`DEV_FLUSH_MODE`** — debug convenience, default off. SamDesk-Canvas `main()` FLUSHDB's the database named by `REDIS_URL` (`flush_live_redis`) **before** `ensure_supervisor_running()` only when the env var is explicitly truthy (`1` / `true` / `yes` / `on`, case-insensitive). Unset, empty, and `0` / `false` / `no` / `off` do not flush. Enable with `set DEV_FLUSH_MODE=1` (Windows) or `export DEV_FLUSH_MODE=1`. `python -m supervisor` alone does not flush. Ordinary pytest runs fence Redis to `redis://127.0.0.1:6390/0`. `redis_client` flushes that URL, or an explicit `REDIS_URL` that is not the compose bus (`127.0.0.1:6379` / `redis:6379`). It does not fall back to `DEFAULT_REDIS_URL`.

CloudFactory, WorkDispatcher, `SupervisorClient`, and the Supervisor BE all read **`REDIS_URL`**. They connect. They do not start Redis. The Canvas container entrypoint (`docker/entrypoint.py`) starts `redis-server` and sets `REDIS_URL=redis://127.0.0.1:6379/0` before the Canvas process. There is no sibling Redis container and no attach-or-provision fallback.

**Bind.** Inside the container, `redis-server` listens on `0.0.0.0:6379` with persistence off, so Docker can forward the published port. Compose publishes that port as `127.0.0.1:6379:6379` only. Clients inside the container use `127.0.0.1`. Host clients use the same URL. URL resolution goes through `Redis.from_url` — do not hardcode host/port.

Selkies stack: [`docs/humans/container.md`](../../docs/humans/container.md).

## Keys

| Package | Redis type | Key / pattern | Doc |
|---------|------------|---------------|-----|
| `SUPERVISOR:LAUNCHREQUEST` | stream | `SUPERVISOR:LAUNCHREQUEST` | [supervisor.md](supervisor.md#supervisorlaunchrequest) |
| `SUPERVISOR:KILLREQUEST` | stream | `SUPERVISOR:KILLREQUEST` | [supervisor.md](supervisor.md#supervisorkillrequest) |
| `NODEEXIT` | stream | `NODEEXIT` | [supervisor.md](supervisor.md#nodeexit) |
| `RUNNINGNODES` | hash | `RUNNINGNODES:<unique_id>` | [supervisor.md](supervisor.md#runningnodesunique_id) |
| Supervisor singleton | string | `SUPERVISOR:SINGLETON` | [supervisor.md](supervisor.md#supervisorsingleton) |
| Supervisor alive | string (TTL) | `SUPERVISOR:ALIVE` | [supervisor.md](supervisor.md#supervisoralive) |
| `WORK` | hash | `WORK:<order_id>` | `samdesk_contracts.wire.work` |
| `WORK` | pub/sub | `WORK:<sink_id>` | `samdesk_contracts.wire.work` |
| Scheduler queue | list | `SCHEDULEQUEUE:<sink_id>` | `samdesk_contracts.wire.schedule` |
| Scheduler mode | hash | `SCHEDULEMODE:<sink_id>` | `samdesk_contracts.wire.schedule` |
| Scheduler targets | hash | `SCHEDULETARGET:<sink_id>` | `samdesk_contracts.wire.schedule` |
| Scheduler job | hash | `SCHEDULEJOB:<order_id>` | `samdesk_contracts.wire.schedule` |
| `CLOUDFINISHED` | stream | `CLOUDFINISHED` | `samdesk_contracts.wire.cloud` |
| Cloud run | hash | `CLOUDRUN:<agent_id>` | `samdesk_contracts.wire.cloud` |
| `AGENTTRACE` (db 1) | stream | `AGENTTRACE` | [Agent traces](#agent-traces-db-1) |
| `AGENTLOG` (db 1) | stream | `AGENTLOG` | [Agent traces](#agent-traces-db-1) |
| Trace meta (db 1) | hash (TTL) | `TRACEMETA:<agent_id>` | [Agent traces](#agent-traces-db-1) |

## Agent traces (db 1)

CloudFactory and CloudRemote write through `samdesk_contracts.trace.TraceFile`; the Engine's trace-sync thread (`samdesk_engine.trace_sync.TraceSync`) is the file exporter. Any other reader can follow the same streams with its own consumer group or plain `XREAD`.

| Key | Type | Fields | Retention |
|-----|------|--------|-----------|
| `AGENTTRACE` | stream | `agent_id`, `graph`, `issue`, `record` (one JSON trace record: `ts`, `kind`, `agent_id`, …) | `XADD MAXLEN ~ 200000` |
| `AGENTLOG` | stream | `agent_id`, `node` (`SAMDESK_NODE`), `graph`, `issue`, `ts`, `level`, `line` (the session line without the agent suffix) | `XADD MAXLEN ~ 100000` |
| `TRACEMETA:<agent_id>` | hash | `graph`, `issue`, `node` — read by a backend that reattaches after a restart | `EXPIRE` 7 days, refreshed on each open |

`agent_id` (the `bc-` id, also on `CLOUDRUN` / `REMOTERUN`) groups one run; `run` records also carry `run_id` and `order_id`. The Engine reads both streams as group `engine-trace-sync`, consumer `engine`, and acknowledges an entry only after it is on disk (at least once). It files them under `metrics/Traces/<graph>/issue-<n>/<agent_id>.jsonl` (records) and `<agent_id>.log` (`<ts> [<level>] <node>: <line>`). While Redis is unreachable a writer appends records to the `.jsonl` itself and retries Redis after 30 s.

## Encoding

- All field values are **strings** (Redis hash/stream convention).
- Clients use `decode_responses=True`.
- Booleans on the wire are `"true"` / `"false"` (see `bool_field` in `samdesk_contracts.wire/_fields.py`).
- Empty string `""` is used for unused optional fields (e.g. `pr_url` on error paths, Supervisor `parameters`).

## Code references

Every package above is defined exactly once, and every writer imports it from
there. A node shipping its own `redis_packets.py` is a bug, not a shortcut:

- `SamDesk-Contracts/samdesk_contracts/wire/factory.py` — status vocabulary
- `SamDesk-Contracts/samdesk_contracts/wire/work.py` — `WORK` hash + sink PUBLISH
- `SamDesk-Contracts/samdesk_contracts/wire/cloud.py` — `CLOUDFINISHED`, `CLOUDRUN`

Supervisor keys/streams (Canvas-owned BE):

- `SamDesk-Contracts/samdesk_contracts/supervisor_client.py` — stream names, `RUNNINGNODES`, `SupervisorClient`
- `SamDesk-Contracts/samdesk_contracts/node_runtime.py` — `NODEHB`, `NODE:SHUTDOWN`
- `SamDesk-Contracts/samdesk_contracts/trace.py` — `AGENTTRACE`, `AGENTLOG`, `TRACEMETA` (db 1)
- `SamDesk-Canvas/supervisor/` — the BE that consumes the supervisor streams
