# Redis conventions

MegaDesk processes communicate over a shared local Redis. All clients connect via
``REDIS_URL`` (default ``redis://127.0.0.1:6379/0``). Streams and hashes share
the database named by that URL.

Two families share that database:

1. **Supervisor** (LAUNCHREQUEST / KILLREQUEST / NODEEXIT streams; RUNNINGNODES / singleton / alive / NODEHB hashes) — Canvas-owned Supervisor BE and launched BE nodes
2. **WORK** (``WORK:<order_id>`` hash + ``WORK:<sink_id>`` pub/sub) and **CloudFactory** (CLOUDFINISHED stream; CLOUDRUN hashes) — a WORK cable addresses the sink; leftover hashes do not start work

## Connection

| Setting | Convention |
|---------|------------|
| Env var | **`REDIS_URL`** (required standard for all clients) |
| Default | `redis://127.0.0.1:6379/0` (`DEFAULT_REDIS_URL` in `megadesk_contracts`) |
| Resolve helper | `resolve_redis_url()` — explicit arg → `REDIS_URL` → default |
| Connect helper | `redis_connect(url)` — `Redis.from_url` on the database named by the URL |

Do **not** hardcode host/port.

**`DEV_FLUSH_MODE`** — debug convenience, default off. MegaDesk-Canvas `main()` FLUSHDB's the database named by `REDIS_URL` (`flush_live_redis`) **before** `ensure_supervisor_running()` only when the env var is explicitly truthy (`1` / `true` / `yes` / `on`, case-insensitive). Unset, empty, and `0` / `false` / `no` / `off` do not flush. Enable with `set DEV_FLUSH_MODE=1` (Windows) or `export DEV_FLUSH_MODE=1`. `python -m supervisor` alone does not flush. Ordinary pytest runs fence Redis to an unreachable port; `redis_client` may flush the operator URL.

CloudFactory, WorkDispatcher, `SupervisorClient`, and Supervisor provision all read **`REDIS_URL`**. They **do not** start Redis. The Canvas-owned Supervisor BE may attach to an existing Redis at `REDIS_URL` or (when the URL host is loopback) provision Docker Redis if none is reachable.

**Bind.** Auto-provision and `docker compose` both publish Redis as `127.0.0.1:{port}:6379`, not `{port}:6379`. Redis Insight is **opt-in** (`MEGADESK_REDIS_INSIGHT=1` or `docker compose --profile insight up`) and, when started, publishes `127.0.0.1:5540:5540`. Neither service is published on `0.0.0.0`. Do not add `--requirepass` to an operator Redis that is already running. When **creating** a new container, `REDIS_PASSWORD` (if set) is passed as `--requirepass`; `REDIS_URL` must then include that password (`redis://:password@localhost:6379/0`). Existing URL resolution goes through `Redis.from_url` — do not hardcode host/port.

The Canvas container on the compose network uses `REDIS_URL=redis://redis:6379/0` (service DNS). Host processes keep `127.0.0.1`. Selkies stack: [`Docs/container.md`](../../Docs/container.md).

## Keys

| Package | Redis type | Key / pattern | Doc |
|---------|------------|---------------|-----|
| `SUPERVISOR:LAUNCHREQUEST` | stream | `SUPERVISOR:LAUNCHREQUEST` | [supervisor.md](supervisor.md#supervisorlaunchrequest) |
| `SUPERVISOR:KILLREQUEST` | stream | `SUPERVISOR:KILLREQUEST` | [supervisor.md](supervisor.md#supervisorkillrequest) |
| `NODEEXIT` | stream | `NODEEXIT` | [supervisor.md](supervisor.md#nodeexit) |
| `RUNNINGNODES` | hash | `RUNNINGNODES:<unique_id>` | [supervisor.md](supervisor.md#runningnodesunique_id) |
| Supervisor singleton | string | `SUPERVISOR:SINGLETON` | [supervisor.md](supervisor.md#supervisorsingleton) |
| Supervisor alive | string (TTL) | `SUPERVISOR:ALIVE` | [supervisor.md](supervisor.md#supervisoralive) |
| `WORK` | hash | `WORK:<order_id>` | `megadesk_contracts.wire.work` |
| `WORK` | pub/sub | `WORK:<sink_id>` | `megadesk_contracts.wire.work` |
| `CLOUDFINISHED` | stream | `CLOUDFINISHED` | `megadesk_contracts.wire.cloud` |
| Cloud run | hash | `CLOUDRUN:<agent_id>` | `megadesk_contracts.wire.cloud` |

## Encoding

- All field values are **strings** (Redis hash/stream convention).
- Clients use `decode_responses=True`.
- Booleans on the wire are `"true"` / `"false"` (see `bool_field` in `megadesk_contracts.wire/_fields.py`).
- Empty string `""` is used for unused optional fields (e.g. `pr_url` on error paths, Supervisor `parameters`).

## Code references

Every package above is defined exactly once, and every writer imports it from
there. A node shipping its own `redis_packets.py` is a bug, not a shortcut:

- `MegaDesk-Contracts/megadesk_contracts/wire/factory.py` — status vocabulary
- `MegaDesk-Contracts/megadesk_contracts/wire/work.py` — `WORK` hash + sink PUBLISH
- `MegaDesk-Contracts/megadesk_contracts/wire/cloud.py` — `CLOUDFINISHED`, `CLOUDRUN`

Supervisor keys/streams (Canvas-owned BE):

- `MegaDesk-Contracts/megadesk_contracts/supervisor_client.py` — stream names, `RUNNINGNODES`, `SupervisorClient`
- `MegaDesk-Canvas/supervisor/` — the BE that consumes those streams
