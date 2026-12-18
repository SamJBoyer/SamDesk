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
3. **Graph runners** (`RUNNER:*` streams, hashes, and the `RUNNER:GRAPHS` set) — [runner.md](runner.md). The Supervisor serves the lifecycle and back-end streams and keeps `RUNNER:GRAPHS` (wave 2); the runner process that writes the rest is #496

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
| `SUPERVISOR:LAUNCHREQUEST` | stream | `SUPERVISOR:LAUNCHREQUEST` | [supervisor.md](supervisor.md#supervisorlaunchrequest) |
| `SUPERVISOR:KILLREQUEST` | stream | `SUPERVISOR:KILLREQUEST` | [supervisor.md](supervisor.md#supervisorkillrequest) |
| `NODEEXIT` | stream | `NODEEXIT` | [supervisor.md](supervisor.md#nodeexit) |
| `RUNNINGNODES` | hash | `RUNNINGNODES:<unique_id>` | [supervisor.md](supervisor.md#runningnodesunique_id) |
| Supervisor singleton | string | `SUPERVISOR:SINGLETON` | [supervisor.md](supervisor.md#supervisorsingleton) |
| Supervisor alive | string (TTL) | `SUPERVISOR:ALIVE` | [supervisor.md](supervisor.md#supervisoralive) |
| Graph runners | streams, hashes, set | `RUNNER:LIFECYCLE`, `RUNNER:BACKEND`, `RUNNER:CONTROL:<graph>`, `RUNNER:DESIGN:<graph>`, `RUNNER:ACTION:<graph>`, `RUNNER:REPLY:<id>`, `RUNNER:EVENTS:<graph>`, `RUNNER:STATE:<graph>`, `RUNNER:MEMBER:<graph>:<member_id>`, `RUNNER:HB:<graph>`, `RUNNER:GRAPHS` | [runner.md](runner.md#keys) |
| `WORK` | hash | `WORK:<order_id>` | `samdesk_contracts.wire.work` |
| `WORK` | pub/sub | `WORK:<input_id>` | `samdesk_contracts.wire.work` |
| `CLOUDFINISHED` | stream | `CLOUDFINISHED` | `samdesk_contracts.wire.cloud` |
| Cloud run | hash | `CLOUDRUN:<agent_id>` | `samdesk_contracts.wire.cloud` |
| Claude cloud run | hash | `CLAUDECLOUDRUN:<session_id>` | `samdesk_contracts.wire.claude_cloud` |
| Claude cloud config | hash | `CLAUDECLOUD:CONFIG`, `CLAUDECLOUD:LASTERROR`, `CLAUDECLOUD:REASON:<order_id>` | `samdesk_contracts.wire.claude_cloud` |
| Claude Code run | hash | `CLAUDECODERUN:<run_key>` | `samdesk_contracts.wire.claude_code` |
| Claude Code held line | list, hash | `CLAUDECODEQUEUE:<input_id>`, `CLAUDECODEQUEUEMETA:<input_id>` | `samdesk_contracts.wire.claude_code` |
| `AGENTTRACE` (db 1) | stream | `AGENTTRACE` | [Agent traces](#agent-traces-db-1) |
| `AGENTLOG` (db 1) | stream | `AGENTLOG` | [Agent traces](#agent-traces-db-1) |
| Trace meta (db 1) | hash (TTL) | `TRACEMETA:<agent_id>` | [Agent traces](#agent-traces-db-1) |

## WORK delivery

`dispatch_work` does `HSET WORK:<order_id>`, then `PUBLISH WORK:<input_id>` with `{"key": "WORK:<order_id>"}`. Pub/sub keeps nothing for a subscriber that is not there, so the receiver count that `PUBLISH` returns is the only proof an order was heard.

- **Who publishes.** Issue Selector in WORK_ORDER mode and Merge Resolver each post a hash for Task Stage. Work Stage (`WorkOrderStage`) posts one when its WHEN fires (never on a value change) with REPO, TARGET, and COMMAND all set and not equal to the order already delivered (a WHEN also retries an undelivered one): a branch TARGET is `ref`; `#N` or an issue URL sets `issue`, and the instructions name that issue. Task Stage listens on its own channel. With WHEN unconnected it forwards one TASK to the cabled factory on arrival. With WHEN cabled it holds the newest unsent order until the pulse. A pulse that arrives first stays armed (`ARM_SEC`, 2 s) and releases the next order inside that window. One pulse, one TASK. The package field `when` stays `now`. The listener thread owns Task Stage's Redis client; a WHEN on the frame thread only records the release.
- **`WorkUndelivered`** (`samdesk_contracts.wire.work`, a subclass of `WorkUnrouted`) is raised when `PUBLISH` reaches 0 receivers. It carries `order_id`, `input_id`, and `delivered` (order ids of the same dispatch that did reach a listener). `dispatch_to_inputs` (used by the canvas's `dispatch_to_connected_inputs` and by a runner's headless bus) tries every cabled input, then raises one aggregate, so a dead factory does not strand the others.
- **Held orders keep their claim (#551).** A stage that holds an order for a WHEN sets `held_by` (`<graph>:<member_id>`; `HELD_BY_FIELD`) on the WORK hash and clears it when it sends or replaces the order or is deleted. `issue_claims` treats that as claimed however long it is held, but only while `RUNNER:MEMBER:<holder>` or `RUNNER:KEPT:<holder>` exists. Stages drop `held_by` from the package they forward.
- **The orphan hash is kept.** It is the only record of what was lost, and a hash never starts work by itself (factories launch on a signal or from `CLOUDQUEUE:<input_id>`, never from a scan of `WORK:*`). Deleting it would also hide it from a person inspecting Redis. The sender tells its user "not delivered", so the order is not claimed.
- **TaskStage and Switch** forward with `dispatch_work`. A dead downstream factory raises `WorkUndelivered` inside the forward; the node shows it on its face and in the canvas log (`log_fe_error`), and keeps listening. Their own subscription is re-established with backoff (0.5 s doubling to 8 s) until shutdown; an order published while a node is between connections is refused at its sender, not dropped.
- **Optional field `fixes_pr`** (`FIXES_PR_FIELD`): the number of the pull request a fix order is for. Merge Resolver sets it. A factory that sees it treats the order as a fix on that pull's branch whatever the branch is called, so an open pull whose head is `dev` or `main` does not get a second pull request and `Closes #N`. When it is absent the factory still infers a fix from `ref` (anything except `dev`, `agents`, `master`, `main`). TaskStage and Switch carry unknown WORK fields through unchanged. CursorCloudFactory also copies it onto the `CLOUDRUN` hash as an extra field (`parse_cloudrun` ignores it).
- **Extra `CLOUDRUN` fields (manager state, not wire).** `cancel_pending` (`"1"`), `settle` (`drop`, `handoff`, `fix_url`, `fix_done`; constants in `wire.cloud`) and `settle_url` mark a run whose agent is being stopped. The manager writes them before it first asks Cursor to stop the agent (a handoff, #533) and keeps them while a `cancel` fails. The hash stays live and `poll_runs` retries only the cancel, then finishes what was waiting. A reader that sees `cancel_pending` should treat the run as still billing. The board shows a non-terminal `handoff` / `fix_url` run as running, `PR open · stopping agent`, never as completed.
- **`CLOUDRUNWATCH:<agent_id>` / `REMOTERUNWATCH:<agent_id>` (manager state, not wire).** After a handoff the back-end keeps asking Cursor about the stopped agent for `WATCH_AFTER_HANDOFF_SEC` (30 minutes) and cancels any run it finds. Hash with `order_id`, `until` (epoch seconds), `relapses` (runs found and cancelled). It sits outside the `CLOUDRUN:*` / `REMOTERUN:*` scan on purpose, so nothing that reads live runs or claims a ticket sees it. The key is deleted when the window ends and also carries a TTL.
- **ClaudeCloudFactory (#556).** `wire.claude_cloud`. Live hashes are `CLAUDECLOUDRUN:<session_id>` (the Managed Agents session id, `sesn_...`, in the place of the `bc-` agent id; same fields as `CLOUDRUN`, `run_id` repeats the session id). Outcomes are the shared `CLOUDSETTLED:<order_id>` rows and `CLOUDFINISHED` stream, `CLOUDQUEUE` / `CLOUDQUEUEMETA` / `CLOUDLAUNCHING` are shared, and the post-handoff watch key is `CLAUDECLOUDRUNWATCH:<session_id>` (outside the `CLAUDECLOUDRUN:*` scan). `claims.issue_claims` scans `CLAUDECLOUDRUN:*` too. `CLAUDECLOUD:CONFIG` (hash: `agent_id`, `agent_version`, `environment_id`, `vault_id`, `model`, `updated_at`) is written only by `python -m ClaudeCloudManager setup` and read at every launch, which refuses to run without `agent_id`, `agent_version` and `environment_id`. `CLAUDECLOUD:LASTERROR` (hash: `kind` `auth` or `credit`, `message`, `at`) keeps the newest account-level fault a launch hit, for `doctor`. `CLAUDECLOUD:REASON:<order_id>` (hash: `reason`, `at`; expires after 7 days, #558) says why a followed session failed (`budget reached`, ...); the back-end writes it when a poll reports an error, and the ClaudeCloudFactory board shows it beside the failed order. The session's own bookkeeping rides in its API `metadata` (`order_id`, `issue`, `graph`, `branch`, `repo`, `kind`, `fixes_pr`), not in Redis.
- **`CLOUDQUEUE:<input_id>`** is the only restart path of both factories (CursorCloudFactory holds an order here while it waits out a retryable launch failure, CursorRemoteFactory while it waits for a machine): on start the back-end recovers the orders listed there, and only those addressed to its input with no run (`CLOUDRUN` / `REMOTERUN`) and no settled row (`CLOUDSETTLED`). An aborted, rejected, launched or finished order is therefore never launched again. It does not scan `WORK:*`.
- **`CLOUDQUEUEMETA:<input_id>`** (hash, order id to JSON `{"attempts", "retry_at"}` with `retry_at` in epoch seconds) keeps the retry state of a held order whose launch failed, so a restart neither resets its attempt count nor ignores the provider's retry delay. Its name does not match `CLOUDQUEUE:*`. The line and this hash are rewritten only when they change.
- **ClaudeCodeFactory (`wire.claude_code`, #555).** The Claude Code CLI (run in the agent-host container) reuses the whole cloud loop (`CloudFactoryManager`, through `runtime=`) with its own key names, so a Cursor board never follows a Claude process:
  - `CLAUDECODERUN:<run_key>` (hash): the `CLOUDRUN` fields, plus `pid` (the process-group leader), `session_id` (same as `run_id`; the back-end picks it with `--session-id`), `branch`, and `input_id` (the member that launched it; `MAX_AGENTS` counts per member). `run_key` is `cc-<order_id>`. `parse_cloudrun` returns these four extras (empty on a row that lacks them). Manager state `events_offset` and `stream_summary` sit on the same hash. The agent runs in the agent-host container; its job and run files (never Redis) are `source/contracts/agent-control.md`, and a restarted back-end follows the run through `agent-control/runs/<order_id>/state.json`.
  - `CLAUDECODEQUEUE:<input_id>` (list) and `CLAUDECODEQUEUEMETA:<input_id>` (hash): `CLOUDQUEUE` and `CLOUDQUEUEMETA` for this factory (a held order, `MAX_AGENTS` busy or waiting out a retry; recovered on restart, and only those orders). `CloudFactoryManager` picks the names from `self.wire`.
  - The outcome is the shared `CLOUDSETTLED:<order_id>` / `CLOUDFINISHED` (success on `CLOUDSETTLED` only). Here an `error` or `startup_error` row (and its stream entry) carries an extra `detail` field with the reason (no pull request, usage limit, timeout, ...). `parse_cloudfinished` ignores it.
  - A run that ended with no terminal `result` is `error` and is never relaunched (a second launch would open a second pull request). Before any `error` verdict the back-end asks GitHub for a pull request on the run's branch and settles `finished` when there is one.
- **`CLOUDLAUNCHING:<order_id>`** (hash, `started` epoch) is written before a factory asks Cursor to create an agent and deleted once the launch has an answer (an agent hash was written, or a startup error came back). One found without a run (a crash between Cursor minting the agent and the `CLOUDRUN` write) means a paid agent may exist that nothing tracks: the order is never launched again and is settled as `error` with `agent_id` `launch-unknown` ("launch outcome unknown, check Cursor"). An unexpected exception during a launch leaves the mark for the same reason.
- **Undelivered orders.** An unsettled `WORK` hash that is on no `CLOUDQUEUE` line, has no run and was posted more than 90 s ago (sent while the factory was down, or refused as unusable) shows on the board with status `undelivered`. It does not count as `starting`, and REMOVE_QUEUED_ORDER settles it as `cancelled`. It is never launched. A hash with no `created` (written before that field) is not judged.
- **`CLOUDSETTLED` keeps the ticket.** `publish_finished` copies `issue`, `repo_url` and `repo` from the order's `WORK` hash onto the settled row (not onto the `CLOUDFINISHED` stream entry), and `claims.issue_claims` reads targets from the settled rows too, so a claim outlives the expiring `WORK` hash. A back-end start sweeps (at most 5000 settled rows, once) settled orders whose `WORK` hash has no expiry: it backfills those fields and sets the expiry.
- **WORK fields `created` and keep-for window.** `dispatch_work` stamps `created` (epoch seconds, kept when an order is forwarded). The factory boards sort by it, newest first, and cut only *settled* orders to the 12 most recent; an unsettled order is never cut. `publish_finished` sets a TTL (`SETTLED_WORK_TTL_SEC`, 30 days) on the `WORK:<order_id>` hash of the order it settles. An unsettled hash, including an orphan, never expires. The window is long because `claims.issue_claims` reads the hash for the issue number once the live run is gone: when it ends the order's ticket is no longer held by that order. A hash without `created` (written before this field) sorts as the oldest.

## Agent traces (db 1)

CursorCloudFactory, CursorRemoteFactory and ClaudeCodeFactory write through `samdesk_contracts.trace.TraceFile` (Claude Code's stream-json becomes `run`, `init`, `assistant`, `thinking`, `tool_call`, `tool_result`, `usage`, `cost`, `result`, `error` and `rate_limit` records); the Engine's trace-sync thread (`samdesk_engine.trace_sync.TraceSync`) is the file exporter. Any other reader can follow the same streams with its own consumer group or plain `XREAD`.

| Key | Type | Fields | Retention |
|-----|------|--------|-----------|
| `AGENTTRACE` | stream | `agent_id`, `graph`, `issue`, `record` (one JSON trace record: `ts`, `kind`, `agent_id`, …) | `XADD MAXLEN ~ 200000` |
| `AGENTLOG` | stream | `agent_id`, `node` (`SAMDESK_NODE`), `graph`, `issue`, `ts`, `level`, `line` (the session line without the agent suffix) | `XADD MAXLEN ~ 100000` |
| `TRACEMETA:<agent_id>` | hash | `graph`, `issue`, `node` — read by a backend that reattaches after a restart | `EXPIRE` 7 days, refreshed on each open |

`TraceFile` replaces every secret value with `[redacted:NAME]` before anything is published or appended: `write` redacts each string in the record (keys included) and then serializes, so a secret holding a quote, backslash, or newline is still caught; `log` redacts the line before it collapses whitespace. The Engine files what it reads as is.

`agent_id` (the `bc-` id, also on `CLOUDRUN` / `REMOTERUN`; `cc-<order_id>` for ClaudeCodeFactory, on `CLAUDECODERUN`) groups one run; `run` records also carry `run_id` and `order_id`. The Engine reads both streams as group `engine-trace-sync`, consumer `engine`, and acknowledges an entry only after it is on disk (at least once). It files them under `metrics/Traces/<graph>/issue-<n>/<agent_id>.jsonl` (records) and `<agent_id>.log` (`<ts> [<level>] <node>: <line>`). While Redis is unreachable a writer appends records to the `.jsonl` itself and retries Redis after 30 s.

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
- `contracts/samdesk_contracts/wire/claude_code.py` — `CLAUDECODERUN`, `CLAUDECODEQUEUE` (ClaudeCodeFactory)

Supervisor keys/streams (Canvas-owned BE):

- `contracts/samdesk_contracts/supervisor_client.py` — stream names, `RUNNINGNODES`, `SupervisorClient`
- `contracts/samdesk_contracts/node_runtime.py` — `NODEHB`, `NODE:SHUTDOWN`
- `contracts/samdesk_contracts/trace.py` — `AGENTTRACE`, `AGENTLOG`, `TRACEMETA` (db 1)
- `canvas/supervisor/` — the BE that consumes the supervisor streams
