# Redis conventions

MegaDesk processes communicate over a shared local Redis. Every process occupies a
**pair** of databases — ephemeral streams and persistent hashes — selected by
``resolve_redis_pair()`` from ``REDIS_URL``. The live pair is always ``(0, 1)``.
Pointing ``REDIS_URL`` at db 4 moves the whole pipeline to ``(4, 5)``; db 0 or 1
in the URL stays on the live pair.

Two families share that pair:

1. **Supervisor** (streams on **ephemeral**; RUNNINGNODES / singleton / alive on **persistent**) — Canvas-owned Supervisor BE and launched BE nodes
2. **CloudFactory** (streams on **ephemeral**; run hashes on **persistent**) — WorkDispatcher / AutoIntegrate → CloudFactory

## Connection

| Setting | Convention |
|---------|------------|
| Env var | **`REDIS_URL`** (required standard for all clients) |
| Default | `redis://127.0.0.1:6379/0` (`DEFAULT_REDIS_URL` in `megadesk_contracts`) |
| Resolve helper | `resolve_redis_url()` — explicit arg → `REDIS_URL` → default |
| Pair helper | `resolve_redis_pair()` — live `(0, 1)`; otherwise even `N` → `(N, N+1)` |
| DB selection | Same URL; pass `db=resolve_ephemeral_db(url)` / `resolve_persistent_db(url)` to `Redis.from_url` |

Do **not** hardcode host/port. Prefer `redis_connect(url, db=resolve_ephemeral_db(url))` — redis-py 8 ignores a `db=` keyword when the URL already names a database.

**`DEV_FLUSH_MODE`** — debug convenience, default on. When MegaDesk-Canvas `main()` boots, unless the env var is explicitly falsey (`0` / `false` / `no` / `off`, case-insensitive), it FLUSHDB's live DB 0 then DB 1 (`flush_live_redis_pair`) **before** `ensure_supervisor_running()`. Disable with `set DEV_FLUSH_MODE=0` (Windows) or `export DEV_FLUSH_MODE=0`. Pytest and `python -m supervisor` alone never flush 0/1.

CloudFactory, WorkDispatcher, `SupervisorClient`, and Supervisor provision all read **`REDIS_URL`**. They **do not** start Redis. The Canvas-owned Supervisor BE may attach to an existing Redis at `REDIS_URL` or (when the URL host is loopback) provision Docker Redis if none is reachable.

**Bind.** Auto-provision and `docker compose` both publish Redis as `127.0.0.1:{port}:6379`, not `{port}:6379`. Redis Insight is **opt-in** (`MEGADESK_REDIS_INSIGHT=1` or `docker compose --profile insight up`) and, when started, publishes `127.0.0.1:5540:5540`. Neither service is published on `0.0.0.0`. Do not add `--requirepass` to an operator Redis that is already running. When **creating** a new container, `REDIS_PASSWORD` (if set) is passed as `--requirepass`; `REDIS_URL` must then include that password (`redis://:password@localhost:6379/0`). Existing URL resolution goes through `Redis.from_url` — do not hardcode host/port.

The Canvas container on the compose network uses `REDIS_URL=redis://redis:6379/0` (service DNS). Host processes keep `127.0.0.1`. Operator desktop: [`Docs/container.md`](../../Docs/container.md).

## Databases

Default Redis has indexes 0–15. Live MegaDesk never leaves 0/1. Host pytest owns 14/15.

| DB | Use | Constants |
|----|-----|-----------|
| **0** (live ephemeral) | Default realtime traffic: Supervisor streams `SUPERVISOR:LAUNCHREQUEST` / `SUPERVISOR:KILLREQUEST` / `NODEEXIT`; CloudFactory `CLOUDORDER` / `CLOUDFINISHED` | `REDIS_DB_EPHEMERAL` |
| **1** (live persistent) | `SUPERVISOR:SINGLETON`, `SUPERVISOR:ALIVE`, `RUNNINGNODES:<unique_id>`, `CLOUDRUN:<agent_id>` | `REDIS_DB_PERSISTENT` |
| **14/15** | Host pytest pair. Never handed to an agent. | `HOST_PYTEST_EPHEMERAL_DB` / `HOST_PYTEST_PERSISTENT_DB` |

## Encoding

- All field values are **strings** (Redis hash/stream convention).
- Clients use `decode_responses=True`.
- Booleans on the wire are `"true"` / `"false"` (see `bool_field` in `megadesk_contracts/wire/_fields.py`).
- Empty string `""` is used for unused optional fields (e.g. `pr_url` on error paths, Supervisor `parameters`).

## Package index

| Package | Redis type | Key / pattern | Live DB | Doc |
|---------|------------|---------------|----|-----|
| `SUPERVISOR:LAUNCHREQUEST` | stream | `SUPERVISOR:LAUNCHREQUEST` | 0 | [supervisor.md](supervisor.md#supervisorlaunchrequest) |
| `SUPERVISOR:KILLREQUEST` | stream | `SUPERVISOR:KILLREQUEST` | 0 | [supervisor.md](supervisor.md#supervisorkillrequest) |
| `NODEEXIT` | stream | `NODEEXIT` | 0 | [supervisor.md](supervisor.md#nodeexit) |
| `RUNNINGNODES` | hash | `RUNNINGNODES:<unique_id>` | 1 | [supervisor.md](supervisor.md#runningnodesunique_id) |
| Supervisor singleton | string | `SUPERVISOR:SINGLETON` | 1 | [supervisor.md](supervisor.md#supervisorsingleton) |
| Supervisor alive | string (TTL) | `SUPERVISOR:ALIVE` | 1 | [supervisor.md](supervisor.md#supervisoralive) |
| `CLOUDORDER` | pub/sub + stream | `CLOUDORDER` | 0 | `megadesk_contracts.wire.cloud` |
| `CLOUDFINISHED` | stream | `CLOUDFINISHED` | 0 | `megadesk_contracts.wire.cloud` |
| Cloud run | hash | `CLOUDRUN:<agent_id>` | 1 | `megadesk_contracts.wire.cloud` |

## Code references

Every package above is defined exactly once, and every writer imports it from
there. A node shipping its own `redis_packets.py` is a bug, not a shortcut:

- `MegaDesk-Contracts/megadesk_contracts/wire/factory.py` — status vocabulary
- `MegaDesk-Contracts/megadesk_contracts/wire/cloud.py` — `CLOUDORDER`, `CLOUDFINISHED`, `CLOUDRUN`

Supervisor keys/streams (Canvas-owned BE):

- `MegaDesk-Contracts/megadesk_contracts/supervisor_client.py` — stream names, `RUNNINGNODES`, `SupervisorClient`
- `MegaDesk-Canvas/supervisor/` — the BE that consumes those streams
