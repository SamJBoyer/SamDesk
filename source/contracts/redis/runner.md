# Graph runner protocol (version 1)

Design record for the graph runners project (#492, wave 0 #493). One OS process per running graph (a **runner**) holds that graph's node models, its headless cable bus, and its timers. The Engine's Supervisor manages runners and back-ends. The canvas is a **viewer** of one selected runner. Redis is the only protocol between them.

The code half is `samdesk_contracts.runner` (pure Python, no Dear PyGui, no Redis client):

| Module | Holds |
|--------|-------|
| `runner/protocol.py` | Key names, `VERSION`, request and reply builders and parsers, snapshots, events, heartbeat, deadlines, validation (`ProtocolError`) |
| `runner/model.py` | `NodeModel`, `ModelContext`, `ModelPort`, `ModelSpec`, `check_model_class` |
| `runner/board.py` | `BoardModel`, the shared half of the three list boards (Issue Selector, Branch Selector, Merge Resolver), and their helpers (`clamp_depth`, `row_id`, `plural`) ("Boards" below) |
| `runner/factory.py` | `FactoryModel`, the shared half of the two factory boards (CursorCloudFactory, CursorRemoteFactory), with `OrderRow`, `LiveRow` and `lamp_tip` ("Factories" below) |
| `runner/requester.py` | `send_request(client, request)`: the requester's half of "The exchange" for any family (`XADD`, wait for the reply in reads of at most 1 s, delete the reply key). Never raises: no reply is `timeout` (outcome unknown), an unreachable Redis is `redis_down`. Blocks for up to `timeout_ms`, so call it from a worker |
| `runner/kinds.py` | The one list of cable kinds (`CABLE_KINDS`, which `samdesk_ui.cables.PIN_KINDS` is) and the bus class of each |

Tests: `tests/test_runner_contract.py` (headless); `send_request` in `tests/test_runners_panel.py`.

The viewer half (#504) is outside contracts, because it draws: `samdesk_ui.runner_view` (`RunnerLink`, `RunnerBinding`; no Dear PyGui) and `samdesk_canvas.board.viewer` (`BoardViewer`, the board as a viewer). "The canvas as a viewer" below.

The Supervisor serves lifecycle and back-end requests. Each running graph has a headless process in `samdesk_runtime.runner` that holds its models, cables and scheduler. The canvas subscribes to its selected runner. VisionBoard has no model; its design is stored as graph parameters.

Out of scope here, as in #492: Redis ACLs, Redis persistence, enforcing who may write a stream, and MCP.

---

## Who talks to whom

| Writer → reader | Stream | What |
|-----------------|--------|------|
| canvas (human) → Supervisor | `RUNNER:LIFECYCLE` | start, stop, reload a graph |
| runner → Supervisor | `RUNNER:BACKEND` | keep or release a member's back-end |
| Supervisor → runner | `RUNNER:CONTROL:<graph>` | stop, reload (in process) |
| canvas (human), MCP → runner | `RUNNER:DESIGN:<graph>` | add / remove member, connect / disconnect, set parameters, place, rename, save |
| canvas (operator), MCP → runner | `RUNNER:ACTION:<graph>` | call a node action or a view input |
| replier → requester | `RUNNER:REPLY:<id>` | the one reply to request `<id>` |
| runner → viewers | `RUNNER:EVENTS:<graph>` | status, design, member, when, error |

Lifecycle and design commands never share a stream with operator actions, and runner requests never share one with human commands. A later project can therefore restrict who may `XADD` each stream (ACL key patterns) without changing a key, a field, or a reader.

The runner never spawns a process and never writes `SUPERVISOR:LAUNCHREQUEST`. The Supervisor never runs node logic.

---

## Encoding and version

- All values are strings (`decode_responses=True`), as in [README.md](README.md#encoding). Booleans are `"true"` / `"false"`. Structured values (a member record, parameters, action args, state) are one compact JSON string per field.
- Every stream entry and every hash this protocol writes carries `v` = `"1"` (`VERSION`). A reader refuses any other value, or none, with `bad_version`; a request with the wrong version gets an error reply, not silence.
- Readers ignore fields they do not know, so a later additive field does not need a new version. Removing or changing the meaning of a field does.
- Graph names are graph file stems: non-empty, trimmed, at most 128 characters, no `:`, `/`, `\`, or control character (`check_graph`). Member ids: non-empty, at most 128 characters, no `:` or whitespace (`check_member_id`). Correlation ids: `uuid4().hex`, 32 lowercase hex characters.

## Keys

All in the bus database (db 0, `REDIS_URL`).

| Key | Type | Writer | Readers |
|-----|------|--------|---------|
| `RUNNER:LIFECYCLE` | stream | canvas, MCP | Supervisor (group `supervisor`) |
| `RUNNER:BACKEND` | stream | runners | Supervisor (group `supervisor`) |
| `RUNNER:CONTROL:<graph>` | stream | Supervisor | that runner (group `runner`) |
| `RUNNER:DESIGN:<graph>` | stream | canvas, MCP | that runner (group `runner`) |
| `RUNNER:ACTION:<graph>` | stream | canvas, MCP | that runner (group `runner`) |
| `RUNNER:REPLY:<id>` | stream (TTL 60 s) | whoever serves request `<id>` | that requester |
| `RUNNER:GRAPHS` | set | Supervisor | panel, viewers |
| `RUNNER:HB:<graph>` | hash (TTL 15 s) | runner | Supervisor, panel, viewers |
| `RUNNER:STATE:<graph>` | hash | runner | viewers |
| `RUNNER:MEMBER:<graph>:<member_id>` | hash | runner | viewers, the runner after a restart |
| `RUNNER:KEPT:<graph>:<member_id>` | hash (TTL 30 days) | runner, at a clean `stop` | the next runner of that graph, once |
| `RUNNER:EVENTS:<graph>` | stream | runner | viewers (plain `XREAD`, no group) |

Request streams are trimmed with `XADD MAXLEN ~ 1000` (`STREAM_MAXLEN`), the events stream with `MAXLEN ~ 10000` (`EVENTS_MAXLEN`).

---

## Request and reply

### Request fields

Every request entry has the envelope below, plus the op's own fields.

| Field | Required | Notes |
|-------|----------|-------|
| `v` | yes | `"1"` |
| `type` | yes | `request` |
| `family` | yes | `lifecycle`, `backend`, `control`, `design`, or `action`; must match the stream it is on |
| `op` | yes | One of the family's ops (`OPS`) |
| `id` | yes | Correlation id. The reply goes to `RUNNER:REPLY:<id>` |
| `graph` | yes | The graph the request is about |
| `timeout_ms` | yes | 1 to 120000. Defaults per family below |
| `sender` | no | Free text for logs (`canvas`, `supervisor`, `runner:<graph>`) |

| Family | Default `timeout_ms` |
|--------|----------------------|
| lifecycle | 30000 (a start spawns a process) |
| backend | 10000 |
| control | 10000 |
| design | 5000 |
| action | 15000 |

### Reply fields

One entry on `RUNNER:REPLY:<id>`:

| Field | Notes |
|-------|-------|
| `v` | `"1"` |
| `type` | `reply` |
| `id` | The request's correlation id |
| `ok` | `true` / `false` |
| `result` | JSON. `null` when there is nothing to return or `ok` is false |
| `error` | Error code when `ok` is false, else `""` |
| `detail` | Human-readable text, written for the person or model that asked |

### The exchange

1. The requester builds the request (`protocol.lifecycle_start(...)` and friends), `XADD`s `request.fields()` to `request.stream` with `MAXLEN ~ 1000`, then `XREAD BLOCK <timeout_ms> STREAMS RUNNER:REPLY:<id> 0`. Reading from `0` on a key nobody else uses means a reply written before the read starts is not missed.
2. The replier reads the entry, parses it with `parse_request(fields, family)`, and checks the deadline (below). It does the work, then `XADD RUNNER:REPLY:<id>` the reply and `EXPIRE RUNNER:REPLY:<id> 60`, then `XACK`s the request.
3. The requester parses the reply (`parse_reply`) and deletes the reply key. With no reply inside `timeout_ms`, it reports `timeout_reply(id)` (`ok=false`, `error=timeout`): the outcome is **unknown**, and the requester says so. It then reads the snapshot hashes to find out what happened.

A request that fails to parse still gets a reply when it has a valid `id` (`bad_version` or `bad_request`); with no usable `id` it is logged and acknowledged.

### Deadlines

A request carries no clock reading. Its deadline is the time in its stream entry id (the Redis server clock at `XADD`) plus `timeout_ms`. The replier reads Redis `TIME` and calls `is_expired(entry_id, timeout_ms, now_ms)`. Every party uses the Redis clock, so the canvas, a runner, and Redis may disagree about wall time without effect.

A request read after its deadline is **not executed**. The replier replies `expired` (the requester has usually gone; the reply expires with its key) and acknowledges it. This is what keeps a backlog read by a restarted runner or Supervisor from launching agents nobody is waiting for.

### Consumer groups and redelivery

- The Supervisor reads `RUNNER:LIFECYCLE` and `RUNNER:BACKEND` as group `supervisor` (its existing group name), pending entries first, as it does for `SUPERVISOR:LAUNCHREQUEST`.
- A runner reads its three streams as group `runner`, consumer `<runner_id>`. On start it creates the group at `$` (`MKSTREAM`; `BUSYGROUP` is fine) and reads only new entries (`>`). An entry a dead runner had taken stays pending and is never retried: its requester has already timed out.
- There is no automatic retry. A requester that retries sends a new request with a new id, and only for the idempotent ops below.

### Idempotency

| Op | A repeat |
|----|----------|
| lifecycle `start` | `ok`, `started: false`, same `runner_id` |
| lifecycle `stop` | `ok`, `stopped: false` when not running |
| backend `ensure` | `ok`, the same `unique_id` |
| backend `release` | `ok` when nothing runs |
| design `add_member` | `conflict`: the member id is the requester's own, so it can tell its earlier request landed |
| design `remove_member`, `disconnect` | `unknown_member` / `ok` with `changed: false` |
| design `connect` | `ok` with `changed: false` for a pair that is already cabled (addressing) or the same cable (others) |
| action `call` | **not idempotent**. Never retry an action automatically. |

Within one stream, requests are served in order. Design and action streams are read by one loop, but their relative order is not defined.

---

## Lifecycle: `RUNNER:LIFECYCLE`

Human commands to the Supervisor. The Supervisor keeps the **running set**: the graphs it starts at Engine boot, in the file `graphs/RUNNING` (wave 2), mirrored in Redis as the set `RUNNER:GRAPHS` (rebuilt from the file at boot, deleted at Engine shutdown). Only lifecycle commands change it.

| Op | Fields | Supervisor does | Reply `result` |
|----|--------|-----------------|----------------|
| `start` | `create` (optional bool) | Adds the graph to the running set, then spawns `python -m samdesk_runtime.runner --graph <graph>` if no live runner holds it. With `create=true` and no graph file, writes an empty graph first; without it, a missing file is `unknown_graph`. Replies once the process is spawned, not once it is ready; readiness is the heartbeat with `status=running`. | `{"runner_id", "pid", "started": bool}` |
| `stop` | none | Removes the graph from the running set, sends control `stop`, waits for the process (grace as for back-ends), then kills its process tree and stops every back-end of that graph. Replies when all are gone. | `{"stopped": bool}` |
| `reload` | none | Sends control `reload` and replies with the runner's answer. `not_running` when the graph has no live runner. | the control reply's result |

Spawn: env `SAMDESK_RUNNER_ID` (a fresh `uuid4().hex` per process, `ENV_RUNNER_ID`), `SAMDESK_GRAPH`, `REDIS_URL`, `SAMDESK_LOG_PATH` = `output/logs/<session>/runner-<graph>.md`, and `SAMDESK_GRAPHS_ROOT` (the directory the Supervisor found `<graph>.json` in; the runner loads that file), with the same Job Object / process-group tree as a back-end, cwd `source/`, stdout and stderr appended to the log file. The rest of the environment is the Engine's (a runner hosts the logic the canvas hosts today). A runner is a child of the Engine and dies with it.

Switching which graph the canvas shows sends nothing on any stream. Nothing starts or stops.

### The running-graphs panel (#505)

The human's lifecycle controls are the **graphs** tab of the canvas's Supervisor panel (`samdesk_canvas.panels.runners.RunnersView`). Once a second, on a worker, it reads `RUNNER:GRAPHS` and, for each graph, `RUNNER:HB:<graph>` (state, pid, and the beat age as 15 s minus the key's `PTTL`, so no clock is compared), `RUNNER:STATE:<graph>`, the member hashes named in its `document` (status, error, and each back-end with `NODEHB:<unique_id>` as its lamp), and the newest 60 entries of `RUNNER:EVENTS:<graph>` (the six newest status, design, when and error events, and member events that carry an error, are its activity). States: the heartbeat's status; **not responding** for a graph in `RUNNER:GRAPHS` with no heartbeat; **failed** when, with no heartbeat, `RUNNER:STATE` or the newest `status` event says `failed` (the Supervisor gave up); **redis down** when `RUNNER:GRAPHS` cannot be read. start (any graph file), stop and reload send `lifecycle_*` with `sender=canvas` through `send_request` on a worker, one in flight per graph; the reply, a timeout ("the outcome is unknown") or Redis down goes to the status line and the tab, and the list is re-read. **view** publishes the local channel `CANVAS:VIEW` (`graph`, `path`) and sends nothing on any stream; `CanvasPanel.view_graph` serves it by switching the board's runner link (#504, "The canvas as a viewer"). The viewed graph at boot is the one `graphs/CURRENT` names, as before.

## Control: `RUNNER:CONTROL:<graph>`

Written only by the Supervisor; read only by that graph's runner.

| Op | Runner does | Reply `result` |
|----|-------------|----------------|
| `stop` | Status `stopping`; writes a `RUNNER:KEPT` snapshot of every working member that has state (see "State across a stop"); calls `stop()` on every model; deletes `RUNNER:STATE:<graph>`, every `RUNNER:MEMBER:<graph>:*`, and `RUNNER:HB:<graph>`; replies; exits 0. It does not release back-ends: the Supervisor stops them. | `{}` |
| `reload` | Status `reloading`; for each member `state()`, `stop()`, re-import the node's model module, build the new model, `restore(state)`, `start()`; reseat cables; status `running`. Back-ends are kept and re-`ensure`d (idempotent); the reply waits for those `ensure` replies, at most 7 s. A member whose model fails to build becomes `status=error`; the rest run. | `{"members": n, "errors": n}` |

### State across a stop (#551)

Model state survives a clean stop, so a close/open or a stop/start of a graph keeps a held Task Stage order, Work Stage's `published`, a factory's `dismissed`, and the session claims of Issue Selector and Merge Resolver. A crash already did (the member hashes). The two copies:

| Key | Written | Read | Deleted |
|-----|---------|------|---------|
| `RUNNER:MEMBER:<graph>:<id>` | with every change | by the next runner after a **crash** | by a clean stop, by `remove_member`, by the Supervisor's backstop and start-up cleanup |
| `RUNNER:KEPT:<graph>:<id>` | once, by `_control_stop`, from `state()` before `stop()`; TTL `KEPT_TTL_SEC` (30 days) | by the next runner at load, **once**: the key is deleted after the member's own hash has been written (a crash while loading leaves it) | by `remove_member`; by lifecycle `stop` with `forget=true` (the canvas's Delete Graph); when a graph file is created under the name (lifecycle `start` with `create=true`, the canvas's Save As); by the TTL |

Rules, so restored state never lands on the wrong member:
- Keys are by graph name and member id. A member's `node_name` must match (`canonical_node_name`) or its state is dropped, so changing a member's node type, or reusing a deleted id for another node, starts fresh.
- **Member deleted**: `remove_member` calls the model's optional `forget()` (Task Stage releases its held order's mark), then deletes both keys. A key whose member is not in the file at load is read and dropped.
- **Graph deleted**: the canvas sends lifecycle `stop` with `forget=true` (optional bool, only the Supervisor reads it), which deletes the graph's `RUNNER:KEPT` keys after the runner stopped. A file deleted any other way leaves them for the TTL.
- **Graph renamed or saved as another name**: nothing moves. A copy shares the original's member ids but not its graph name, so it starts fresh and cannot take the original's held order (two graphs must not both send it).
- **Single use**: a kept key is deleted once its member hash exists. The live copy is then the member hash, so a later runner that is killed (not stopped cleanly) cannot bring back state older than the last write. If loading fails before the hash is written, the key stays for the next start.
- **A new file under an old name** (New, or Save As onto a name a deleted graph used) clears that name's kept keys and holds, so it cannot take a deleted graph's held order. Member ids are `uuid4`, so a collision between unrelated graphs is not a practical concern; the cases above are copies of one graph (Save As shares ids).
- A member in `error` or with no model, or with an empty `state()`, keeps nothing.
- `reload` is unchanged (`state()` / `restore()` in memory).

A stage that holds an order for a WHEN also sets `held_by` (`<graph>:<member_id>`, `wire.work.holder_id`) on its `WORK:<order_id>` hash (`wire.work.HELD_BY_FIELD`) and clears it when it sends or replaces the order, when the member is deleted, and (`release_holds`) on `forget` and when a graph file is created under the name. `issue_claims` counts a WORK hash with `held_by` as claimed with no time limit **only while its holder exists**: `RUNNER:MEMBER:<holder>` or `RUNNER:KEPT:<holder>`. A mark whose holder is gone (deleted graph, expired keep, a failed unmark) lapses by itself, so a hold has the lifetime of the keep (30 days) at most. While the runner is crashed and not yet restarted its member hash remains, so the order stays claimed; the 15 minute `SESSION_CLAIM_TTL_SEC` still bounds an order that no stage holds and no factory knows. A newer order replacing a held one clears the old order's mark (it is free again) and the Task Stage note reads `replaced held order <id>`.

## Back-end requests: `RUNNER:BACKEND`

The runner asks; the Supervisor owns the processes (flat ownership). Back-ends stay keyed as today by endpoint and `MEMBER_ID`, now within a graph.

| Op | Fields | Supervisor does | Reply `result` |
|----|--------|-----------------|----------------|
| `ensure` | `member_id`, `endpoint`, `parameters` (JSON object of strings; `backend_ensure` sets `MEMBER_ID`) | Keeps the running back-end for `(graph, member_id, endpoint)`, or launches it exactly as a `LAUNCHREQUEST` would (same env, same `SAMDESK_PARAMETERS`, same log file). `conflict` when another running graph's back-end holds that member id (two graphs copied with *save as* share ids, and so would share `WORK:<member_id>`). `unknown_graph` when the graph is not in the running set. | `{"unique_id", "launched": bool}` |
| `release` | `member_id` | Stops every back-end of that member in that graph. | `{"stopped": n}` |

When the runner sends them:

- `ensure` for every endpoint in the model's `backends` when the member is built (start, reload, `add_member`), with `model.backend_parameters()`. A `no_model` member sends none: until its node has a model that declares them, the canvas keeps launching its back-ends with `LAUNCHREQUEST`.
- On one serial worker, so a `release` never overtakes the `ensure` before it. A refused or unanswered request (`conflict`, `failed`, `timeout`) is an `error` event and the member's `error` text; the runner keeps running.
- `release` when a member is removed by design, and before re-`ensure` when `set_parameters` changes a back-end parameter (the back-end reads parameters only at launch).

What happens to back-ends:

| Event | Back-ends of that graph |
|-------|------------------------|
| lifecycle `stop` | stopped, including ones with unsettled factory runs: a human asked |
| lifecycle `reload` | kept |
| runner crashes (process exit or heartbeat gone) | **kept**. The graph is still in the running set; the Supervisor starts a new runner, whose `ensure`s find them running. A back-end is never reaped because its runner died, and never because of the view |
| Engine shutdown | stopped, with every runner (they are children of the Engine) |

The restart policy for a crashed runner (wave 2, `runners.RestartPolicy`): the `n`-th crash in a row waits 1, 2, 4, 8, 16 s (at most 30 s) and starts a new runner; a runner that ran 60 s before crashing counts as the first crash again. After 5 restarts the next crash gives up: the graph is `failed`, stays in the running set (the next boot, or a lifecycle `start`, tries again), and keeps its back-ends. A crash is a process exit the Supervisor did not ask for, or a process that still runs while `RUNNER:HB:<graph>` is absent or names another `runner_id` more than 15 s after the spawn (hung, which the heartbeat's own 15 s TTL reveals; its tree is killed). On a crash the Supervisor deletes the dead runner's `RUNNER:HB:<graph>` and keeps `RUNNER:STATE` and the member hashes for the next runner's `restore`. On giving up it appends a `status` event (`status=failed`, the reason in `detail`) to `RUNNER:EVENTS:<graph>` and sets `status=failed` on `RUNNER:STATE:<graph>` when that hash exists: the only `RUNNER:*` keys besides the ones in the table above that the Supervisor writes.

---

## Runner state

### `RUNNER:STATE:<graph>` (graph snapshot)

| Field | Notes |
|-------|-------|
| `v` | `"1"` |
| `graph` | |
| `runner_id` | This process |
| `status` | `starting`, `running`, `reloading`, `stopping`, `failed` |
| `rev` | Design revision: 0 at load, +1 per applied design command |
| `document` | The live graph as JSON, in the graph-file format (`members`, `connections`), so a viewer builds without reading the file |
| `path` | Graph file path |
| `started_at` | ISO-8601 UTC |

### `RUNNER:MEMBER:<graph>:<member_id>` (member snapshot)

| Field | Notes |
|-------|-------|
| `v`, `graph`, `member_id`, `node_name` | |
| `status` | `ok`, `no_model` (the node has no model yet: reported, not fatal), `error` |
| `state` | JSON object: `NodeModel.state()` |
| `outputs` | JSON object: latest value of each value or packet output, by pin name (cable brightness in the viewer) |
| `parameters` | JSON object of strings: the live graph parameters |
| `backends` | JSON object: endpoint → `unique_id` |
| `error` | Last error text, `""` when none |

The runner writes a member hash when the model calls `changed()`, when an output value changes, and when status or error changes, coalesced to at most one write per member per 100 ms (`MEMBER_PUBLISH_MIN_SEC`); the latest wins. After a runner crash the next runner reads a member hash whose `node_name` matches and passes its `state` to `restore`, so a crash loses at most the last 100 ms. A clean stop deletes them after writing `RUNNER:KEPT` copies (below); the Supervisor's start-up cleanup deletes whatever a dead Engine left.

### `RUNNER:EVENTS:<graph>`

| `type` | Fields | Meaning |
|--------|--------|---------|
| `status` | `status`, `detail` | The runner's status changed |
| `design` | `rev` | The design changed; re-read `document` from `RUNNER:STATE:<graph>` |
| `member` | every member snapshot field | Written with each member hash write. The whole snapshot, so applying it twice is harmless |
| `when` | `member_id`, `pin` | A WHEN output fired (the viewer flashes the cable). Not stored anywhere else |
| `error` | `member_id` (`""` for the runner), `code`, `detail` | A failure worth showing: a hook raised, an `ensure` was refused, a save failed |

### Attaching a viewer

1. `XREVRANGE RUNNER:EVENTS:<graph> + - COUNT 1` → the cursor (or `0-0` when empty).
2. `HGETALL RUNNER:STATE:<graph>`, then `HGETALL` each member hash named in `document`.
3. `XREAD BLOCK … STREAMS RUNNER:EVENTS:<graph> <cursor>` from then on.

Events between steps 1 and 2 are seen twice; every event is idempotent. Detaching is just stopping the read. Neither step writes anything.

### The canvas as a viewer (#504)

The canvas runs no node logic. Its board views **one** graph's runner, the viewed graph, and is rebuilt from that runner's published state.

**The link** (`samdesk_ui.runner_view.RunnerLink`, one per viewed graph). A daemon thread attaches as above (cursor, `RUNNER:STATE` and the member hashes its `document` names, then `XREAD BLOCK 500` from the cursor) and keeps the latest member snapshots. Once a second it reads `RUNNER:HB:<graph>`, `SISMEMBER RUNNER:GRAPHS` and `RUNNER:STATE`'s `runner_id` / `status`: the runner's **liveness** is the heartbeat's status; else `failed` when `RUNNER:STATE` says so; else **not responding** (in the running set, no heartbeat); else **not running**; **redis down** when Redis refuses. A `RUNNER:STATE` that disappeared (a lifecycle `stop`) detaches the board; one with another `runner_id` (a restart after a crash) re-attaches it. The frame thread drains what the thread read (`drain()`: `attached`, `design`, `when`, `error`, `liveness`, `detached`); the frame tick does nothing else for the view. Requests go out through `send_request` on two serial worker threads, one for design commands and one for actions, so an edit never overtakes the one before it (Issue Builder's `set_draft` reaches the runner before the `FILE_ISSUE` that follows it) and the frame never waits. Closing the link writes nothing.

**The binding.** Each `ModelView` uses a `RunnerBinding`. Its `state()` and `parameters()` read the member snapshot. A widget calls `request`, which validates the action and arguments, queues a `RUNNER:ACTION` request and returns immediately. The next snapshot supplies the display value. The status line reports errors and timeouts. `set_parameters` sends a design command. The frame thread runs `render(state)` after a snapshot changes and `frame(dt)` for animation and widget edits.

**Echo suppression.** A view keeps showing what the human did (a typed character, a ticked box) until the runner answers. A `member` event published before the runner served the request would draw the older value over it, so a binding holds back `render` while any of its requests is in flight and for 0.3 s (`QUIET_SEC`) after the last reply, then draws the newest snapshot.

**The board** (`samdesk_canvas.board.viewer.BoardViewer`, `DisplayEngine.viewer`):

- Each member's view is built from its document record and bound to its snapshot. A new member waits up to 2 s for its first snapshot (the runner writes the member hash just after the `design` event), so a view never builds on an empty state. A node this canvas does not have is kept aside, as the graph model always has.
- A `design` event (or an attach) applies the new `document`: members added and removed, cables reseated to match `connections` (a cable widget appears or goes only from the document), positions followed. A position moves a node only when it changed in the document, and never while the board's own `place` for that node is in flight or its revision has not arrived, so a drag is not snapped back by an unrelated edit.
- Design edits are design commands, never local changes: a drop is `add_member` (the board picks the member id), Delete is `remove_member` (the runner stops the model and releases its back-ends; no `KILLREQUEST`), a cable drag is `connect` after the canvas's own checks (kinds, a parked multiplexer position, an addressing pair once), a cut or the multiplexer's cut is `disconnect`, a settled drag is `place` (with the node's size), Save is `save`, a module drop is `add_member` and `connect` in order, Clear cables is a `disconnect` per cable. The canvas never writes the graph file (`GraphModel.runner_owns_file`).
- Vision Board sends `set_parameters` with `NOTES` / `CONTAINERS` at its commit points ("VisionBoard").
- Cable brightness comes from each member's `outputs` (written onto the canvas cables each frame); a WHEN flash is a `when` event.
- Selection, zoom, pan, layout and the minimap never leave the canvas.

**Switching the view** closes the link, clears the board and opens a link to the other graph: nothing is sent on any stream, so nothing starts or stops, and a viewed graph's back-ends are never touched. `CANVAS:GRAPH` fires, so the graphs tab and the Graph menu follow, and `graphs/CURRENT` records the viewed graph for the next boot.

**Viewing a graph that is not running** (decided in #504). Viewing never starts a graph: viewing from the graphs tab, switching among running graphs, and the graph `graphs/CURRENT` names at boot attach a link and nothing else. A viewed graph with no runner shows an empty board and a banner (`... is not running · start it from Supervisor > graphs, or Graph > Open`); once something starts it, the board attaches by itself. A runner that is not responding or has failed keeps the last board, with a banner saying so; Redis down is shown the same way. The canvas never falls back to running the logic itself. The Graph menu's lifecycle items are explicit human actions: **Open** sends `lifecycle start` and views the graph once it is started (the file must be in the graphs home, where runners load graphs from); **New** sends `lifecycle start` with `create=true` (the Supervisor writes the empty file) and views it; **Delete Graph** sends `lifecycle stop`, deletes the file and views the next graph file; **Save As** sends `save`, then writes a copy of the live document under the new name and does not start it (the copy shares the original's member ids, and two running graphs cannot hold one member's back-end: `ensure` `conflict`). At shutdown the operator app sends the viewed graph `save` (waiting at most 3 s), so parameters changed by actions reach the file, as the old Capture-on-exit did.

**Not yet viewer-aware** (follow-ups): a `set_parameters` from elsewhere does not rebuild a Vision Board view (its notes show on the next attach); the canvas does not send `rename` (MCP does).

### MCP as a requester (#532)

The MCP server (`samdesk_engine.mcp`, `mcp/runners.py`) is a requester of `lifecycle`, `design` and `action` requests, with `sender=mcp`, and a reader of the snapshots. It does not go through the canvas: the Engine's worker thread calls `send_request` and waits for the reply, so a tool returns what the runner answered. It addresses a runner only by graph name; a graph with no `RUNNER:HB:<graph>` heartbeat whose status is `running` is refused before anything is sent (the refusal lists the heartbeats). Reads are `RUNNER:STATE:<graph>` (the document and `rev`, re-read until `rev` reaches the one a design reply named) and `RUNNER:MEMBER:<graph>:<member_id>` (`state`, `outputs`, `parameters`, `backends`, `error`). A `timeout` is reported as an unknown outcome and an `action` is never retried. MCP maps tools to ops as follows: `add_node` is `add_member` (MCP picks the member id), `remove_node` is `remove_member`, `connect` / `disconnect` are the same ops, `set_parameters` is `set_parameters`, `rename_node` is `rename`, `arrange` is one `place` per member that moves, `save_graph` is `save` (a copy under another name is a file copy of the saved file, never started: it shares member ids), `open_graph` / `new_graph` / `close_graph` are lifecycle `start`, `start` with `create=true`, and `stop`, and `call_action` is action `call`.

---

## Actions: `RUNNER:ACTION:<graph>`

| Op | Fields | Reply `result` |
|----|--------|----------------|
| `call` | `member_id`, `action`, `args` (optional JSON object) | The method's return value as JSON |

The runner finds the action with `model.find(action)` (public `actions` first, then view `inputs`; case ignored), validates `args` with `NodeAction.check_args`, and calls the model method on its loop. Errors: `unknown_member`, `unknown_action`, `bad_request` (arguments; the detail is `ActionError`'s text, which names what is accepted), `failed` (the method raised; detail is the exception text), `not_running` (member `no_model` or `error`).

## Design commands: `RUNNER:DESIGN:<graph>`

Records use the graph-file shapes exactly, so the graph JSON format does not change.

| Op | Fields | Runner does |
|----|--------|-------------|
| `add_member` | `member`: a member record (`member_id` chosen by the requester, `node_name`, `position`; optional `type`, `nickname`, `parameters`, `data`) | Adds it, builds its model, `ensure`s its back-ends |
| `remove_member` | `member_id` | Cuts its cables, `stop()`s and drops the model, `release`s its back-ends, deletes its member hash |
| `connect` | `connection`: `{src: {member_id, name, role: out}, dst: {member_id, name, role: in}, kind}` | Same rules as the canvas: kinds must match (`kinds_compatible`), a non-addressing input takes one cable (a new one replaces it), an addressing pair is cabled once. A legacy kind is seated (`canonical_kind`), and so is a legacy pin name the model no longer declares (`graph_file.LEGACY_PIN_NAMES`) |
| `disconnect` | `connection` | Cuts that cable |
| `set_parameters` | `member_id`, `parameters` (at least one) | `model.set_parameters`; unknown names are `bad_request`. A `no_model` or `error` member has nothing to check names against: its graph strings are kept as given (written to the file, and handed to a model built later) |
| `place` | `member_id`, `position` `[x, y]`, optional `size` `[w, h]` | Updates the member record (`position`, `data.width` / `data.height`). No model sees it |
| `rename` | `member_id`, `nickname` (non-blank; runs of whitespace collapse to one space) | Sets the member record's `nickname`. No model sees it. `changed: false` when it already reads so |
| `save` | none | Captures every model's `parameters()` into the document, then writes the file |

Every applied command bumps `rev`, emits a `design` event, and writes the graph file atomically (temp file and rename, as `GraphModel` does), so the file always matches the live design after a reply. A command that changes nothing (`changed: false`) leaves `rev` and the file alone, except `save`, which always writes. When the write fails the change is still live: the reply is `failed` and its detail says so, and an `error` event is emitted. `save` exists for parameters: values changed by operator actions and view inputs live in the models and reach the file only on `save` (today's Capture). Reply `result`: `{"rev": n, "changed": bool}`. A module drop is a sequence of `add_member` and `connect` commands.

Selection, zoom, pan, and the minimap are view-local and never reach the runner.

---

## Heartbeat, Redis down, orphans

`RUNNER:HB:<graph>`: `v`, `graph`, `runner_id`, `pid`, `host`, `status`, `beat_at` (ISO-8601 UTC). Refreshed every 5 s with `EXPIRE 15` (the same numbers as `NODEHB`). The runner is alive when the key exists and its `runner_id` is the one the Supervisor spawned. A graph in `RUNNER:GRAPHS` with no heartbeat is "runner not responding".

- **Redis down.** A runner that cannot reach Redis logs `Redis down` to its session log and keeps trying; after 20 s (`REDIS_DOWN_EXIT_SEC`) it exits non-zero, as a back-end's `NodeRuntime` does. The canvas and the Supervisor show "Redis down" themselves when they cannot connect; nothing in this protocol can report it.
- **No Supervisor.** A runner also exits when `SUPERVISOR:ALIVE` has been absent for 20 s: nobody owns it.
- **Orphans.** The Supervisor's start-up cleanup treats `RUNNER:HB:*` like `NODEHB:*`: it kills a still-live pid on this host and deletes the `RUNNER:HB:*`, `RUNNER:STATE:*`, and `RUNNER:MEMBER:*` keys and the `RUNNER:GRAPHS` set a dead Engine left. Request streams are left alone; their entries expire by deadline.

## Errors

| Code | Meaning |
|------|---------|
| `bad_version` | `v` is not `"1"` |
| `bad_request` | A field is missing or malformed, or action arguments do not fit |
| `unknown_graph` | No such graph file, or the graph is not in the running set |
| `unknown_member` | No such member in the graph |
| `unknown_action` | The member's model has no such action or input |
| `not_running` | No live runner, or the member has no working model |
| `conflict` | Already exists, kinds do not match, or a member id is held by another graph |
| `expired` | Read after its deadline; not executed |
| `failed` | The work raised; `detail` says what |
| `timeout` | Requester only: no reply in time; outcome unknown. Never written to Redis |
| `redis_down` | Requester or log only |

---

## Node model

`samdesk_contracts.runner.model.NodeModel` is the abstract base. It imports nothing but contracts, so it lives there. A node's model is a module beside its entry point (`pulse_model.py`), imports no Dear PyGui, and the entry module exposes `get_model_spec() -> ModelSpec(name, model)` beside `get_fe_spec` (`MODEL_SPEC_FUNCTION`). A node with no `get_model_spec` is reported `no_model`.

### Declarations (class attributes)

| Attribute | Meaning |
|-----------|---------|
| `node_name` | Catalog name |
| `pins` | `PinSpec` tuple: the pins the view draws, by name, kind, and role |
| `parameter_names` | From `parameters.yaml` (`load_parameter_names(__file__)`) |
| `backends`, `backend_parameter_names` | Endpoints to `ensure` for this member, and the parameters they launch with |
| `actions` | The node's existing `ACTIONS` tuple (`API.md`, `tests/test_action_parity.py`), unchanged |
| `inputs` | Private view inputs (`NodeAction`s not in `API.md`, never offered to MCP): a slider moved, a field typed |
| `address_sink` | The runner subscribes `WORK:<member_id>` and calls `on_address`. Only for a node whose addressing input is served in the model (Task Stage, Switch). A node whose back-end listens there (the factories) leaves it `False`, or `PUBLISH` would count the runner as a listener and hide a dead back-end |
| `tick_hz` | `0` (default) for no tick, else at most 10 (`MAX_TICK_HZ`) |

An action or input is served by the model method named by the last dotted part of its `fn` (`"task_stage_app.stamp"` → `self.stamp(**args)`; no `tag_prefix`), so the existing declarations serve the model as they are. `check_model_class(cls)` lists every break of these rules (unknown kinds, two pins with one name and role, more than one addressing input, `address_sink` with a back-end, a missing method, `tick_hz` out of range).

### Hooks

| Hook | Required | Called |
|------|----------|--------|
| `__init__(ctx)` | | With `ModelContext(graph, member_id, port, parameters, redis_url)`. Build state; emit nothing yet |
| `state() -> dict` | yes | Whenever the runner publishes or reloads. JSON-ready; everything a view shows and a reload must keep |
| `restore(state)` | yes | Before `start()` after a reload or a runner restart. Must accept an older or empty dict: ignore unknown keys, default missing ones |
| `start()` | | Once, after restore and after cables are seated. Arm timers, start subscriptions, emit initial outputs |
| `stop()` | | Before removal, reload, or exit. Cancel timers and workers |
| `on_value(pin, value)` | | A value or packet input changed; `None` means the cable was cut |
| `on_when(pin)` | | A WHEN input fired |
| `on_address(pin, fields)` | | A `WORK` hash arrived (`address_sink` only); `pin` is the one addressing input |
| `tick(dt)` | | `tick_hz` times a second with the real elapsed seconds. No frame tick exists |
| `on_parameters(changed)` | | Parameters changed by `set_parameters` |
| `pin_live(pin, role) -> bool` | | Whether a declared pin takes a cable now. Default: `PinSpec.live`. A model with a cable multiplexer answers from its live position (Issue Selector's `MUX`) |

Concrete helpers: `emit_value(pin, value)`, `emit_when(pin)`, `emit_json(pin, packet)`, `emit_work(pin, contract) -> order ids`, `forward_work(pin, fields) -> order ids`, `read(pin)`, `connected(pin)`, `changed()`, `parameters()`, `set_parameters(values)`, `backend_parameters()`, `find(name)`, `call(name, args)`. The emit helpers refuse a pin the model did not declare as an output of that bus class.

`emit_work` makes an order: one new `WORK` hash per cabled sink (`port.dispatch`, `wire.work.dispatch_to_inputs`: a fresh `order_id`, `output_id` and `graph` of the sender). `forward_work` passes on an order that arrived in `on_address` (`port.forward`, `wire.work.forward_to_inputs`): the first sink gets the order's own `order_id` (claims and factory runs follow it), further sinks a fresh one, `where` / `graphtype` become each sink's node name, the old `input_id` is dropped, nothing of the forwarder is stamped, and a sink that is the sender itself is skipped. Task Stage and Switch forward; they always have (the hashes are what the canvas wrote before #501). Errors are `dispatch`'s; `WorkUndelivered` reads `not listening — <ids> missed order <id>`.

### Rules

- **One thread.** The runner calls every hook on its loop thread. Nothing blocks it: GitHub, git, and Redis scans go through `ctx.port.submit(fn, on_done, on_error)`, whose callbacks come back on the loop. Timers are `ctx.port.call_later(delay, fn)`.
- **Order.** Bus delivery is synchronous and in call order. A model that writes outputs and then emits WHEN delivers the values to every sink before any WHEN handler runs.
- **State vs parameters.** Parameters are graph strings, saved in the file. State is runtime, published in the member hash, never saved in the file. `restore` gets state only; parameters come in `ctx`.
- **Redis.** A model may read the existing wire keys (factory models read `CLOUDRUN` and `CLOUDQUEUE`) with its own client from `ctx.redis_url`, off the loop. It does not write `RUNNER:*` keys: the runner publishes for it.
- **Logging.** Logger `samdesk.node.<node_name>`; the runner's session log is `runner-<graph>.md`.

### Recipe: giving a node a model (wave 3)

1. **Model module** beside the entry module, named `<node>_model.py` (`pulse_model.py`). It imports `samdesk_contracts` only: no Dear PyGui, no `samdesk_ui`, no `_app` module. One class, `class PulseModel(NodeModel)`.
2. **Declarations** as class attributes:
   - `node_name = "Pulse"`, the catalog name (the manifest entry name).
   - `pins = PINS`: reuse the `PinSpec` tuple from `<node>_actions.py`; pin names are what cables and `emit_*` use.
   - `parameter_names = load_parameter_names(__file__)` when the node has a `parameters.yaml` beside it (the same names `get_fe_spec` uses).
   - `backends = ("CursorCloudFactory",)` and `backend_parameter_names = (...)` when the node has a back-end: the endpoint names (`BeSpec.name`, the old `FeSpec.backends`) and the subset of parameters the back-end launches with (the old `FeSpec.backend_parameters` keys). The runner `ensure`s them with `MEMBER_ID` added. A back-end-only node is just these declarations plus `state()` returning `{}` and an empty `restore()`.
   - `actions = ACTIONS` (the public tuple, unchanged, still matched to `API.md`), `inputs = (...)` for view-only controls, `address_sink`, `tick_hz`.
3. **Methods.** `state()` / `restore(state)` are required. Each action or input is served by the method named by the last dotted part of its `fn` (`fn="pulse_app.pulse"` → `def pulse(self)`), with the action's parameters as keyword arguments. Hooks as in the table above; outputs go out with `emit_value` / `emit_when` / `emit_json` / `emit_work`; slow work with `self.ctx.port.submit`, timers with `self.ctx.port.call_later`.
4. **Entry module** (the `SamDesk.nodes` target) adds `get_model_spec` beside `get_fe_spec`, and imports the view lazily. The runner imports the entry module to call `get_model_spec`, so loading a model must never import Dear PyGui, `samdesk_ui`, or the `_app` module (`tests/test_simple_source_models.py::test_loading_the_model_specs_imports_no_dear_pygui` checks the migrated nodes; add yours to it):

   ```python
   import importlib
   from samdesk_contracts.runner.model import ModelSpec
   from pulse_actions import ACTIONS, PINS, SUMMARY
   from pulse_model import PulseModel

   _VIEW = "pulse_app"

   def get_model_spec() -> ModelSpec:
       return ModelSpec(name="Pulse", model=PulseModel)

   def get_fe_spec(parameters=None):
       view = importlib.import_module(_VIEW)  # only the canvas calls this
       ...  # FeSpec(default_width=view.DEFAULT_WIDTH, build=..., read_parameters=view.read_parameters, ...)
   ```

   Names older callers imported from the entry module (`from pulse_node import pulse`) come through a module `__getattr__` that loads the view on first use. A view with `preview_fixtures` gets a one-line forwarder in the entry module, because `tools/scripts/node_preview.py` looks for it beside `build`. Add `<node>_model` to `py-modules` in `pyproject.toml`.
5. **Check** `check_model_class(PulseModel) == []` in the node's test, and drive the model on a `samdesk_runtime.ModelHost` with no Redis for logic tests (see `tests/test_runtime.py`, `tests/test_graph_runner.py`, and the fixture nodes in `tests/runner_nodes/`).
6. **View.** Reduce `<node>_app.py` to a view on `samdesk_ui.hosted_model.ModelView`. The public `_app` functions the actions name (`pulse_app.pulse(tag_prefix)`) stay and only forward to the view, so `API.md`, `ACTIONS`, and `tests/test_action_parity.py` do not change. Pure helpers that old tests import from `_app` move to the model module and are re-exported from `_app`.
7. **Tests.** Check widget interactions against the viewer. Exercise logic headlessly on a `ModelHost` (`tests/test_simple_source_models.py` is the pattern: list the node in `MODELS`, or write a file of the same shape).

Discovery: `samdesk_contracts.discovery.model_spec_of(module)`, `node_module(name)` (imports one node only), `load_model_spec(name)`, `discover_models()`. Reload re-imports the model module (`spec.model.__module__`), then the entry module, then calls `get_model_spec()` again.

### How a view binds

A view is the Dear PyGui half. It holds no logic and no state beyond what is on screen.

- It is built from the member snapshot and redrawn from `member` events: every label, list, and lamp is a function of `state`, `outputs`, `parameters`, `status`, and `error`. Text a view shows is computed by the model and put in `state`, so a view and an MCP read agree.
- Every click, keystroke, or slider move becomes an action request (`action_call`) for a public action or a view input. The view does not apply the change itself; the next `member` event does. A reply with `ok=false` goes to the status line.
- Design edits (drop, delete, cable, drag end, parameter typed in a design field, save) become design commands.
- Cable brightness comes from `outputs`, WHEN flashes from `when` events.

## Boards

Issue Selector, Branch Selector and Merge Resolver are one instrument with different rows (#500). Their shared logic is `samdesk_contracts.runner.board.BoardModel` (contracts only, so a runner and the canvas both import it); each node's model subclasses it (`issue_selector_model.IssueSelectorModel` and so on); the shared view is `samdesk_ui.board.PollBoard`, a `ModelView`.

- **REPO.** `on_value("repo")`: the first URL only records it; a change or a cut clears the board. Nothing fetches until a poll.
- **The poll.** `POLL_REMOTE` (the WHEN input is the usual caller; there is no timer) takes a snapshot on the loop (`_poll_snapshot`), runs `_fetch(snapshot)` on a worker (`ctx.port.submit`), and applies the messages it returns on the loop (`_apply`). A poll asked for during a fetch runs once more after it; before `start()` it waits for the start. Every message names the URL (and Merge Resolver's base) it was fetched for; one for a repo the board no longer reads is dropped. `("client", c)` hands the worker's Redis client (the claims reader's) back to the model.
- **Claims, modes, filters, conflict lists, WHEN.** Model state: Issue Selector's labeled tickets, its session claims (`SessionOrders`, 15 minutes; restored after a runner crash from `state()["sent"]`, as seconds since each send) and its ring position (`MUX`, `set_mode`, `pin_live`); Branch Selector's branches, pulls and PR / Green / Red; Merge Resolver's rows, fixes in hand, failed fixes and presses. A press writes its output first, then fires WHEN (Issue Selector, Branch Selector), so every sink holds the value or the WORK hash before a WHEN handler runs. `SEND_TICKETS` / `SEND_TICKET` is that press. Status text, lamp and tooltip text are computed in the model and published in `state()`.
- **Views.** `PollBoard` draws the published rows, lamps and labels. Button presses, checkboxes and mode changes send requests to the runner. The same board continues to poll and dispatch when another graph is viewed.

## Factories

CursorCloudFactory and CursorRemoteFactory (#502). Each member is two halves; on a graph in the running set, neither depends on a view.

- **The back-end does the work, all of it.** `CloudFactoryManager` / `CloudRemoteManager` listen on `WORK:<member_id>`, launch the agents, follow them to a pull request, link the pull to its issue (`Closes #N`, `link_pr_to_issue`) and record the outcome (`CLOUDRUN` / `REMOTERUN`, `CLOUDSETTLED`, `CLOUDFINISHED`). The front-end never did any follow-up; #458 (a lost `Closes #N` and a lost completion) was the back-end being stopped when the canvas showed another graph. The back-ends are unchanged.
- **The model holds the board.** `samdesk_contracts.runner.factory.FactoryModel` (subclassed by `cloud_factory_model.CursorCloudFactoryModel` and `cloud_remote_model.CursorRemoteFactoryModel`) reads the keys the back-end writes into the queued, running and completed lists (`state()`: `queued`, `running`, `completed`, `dismissed`, `max_depth`, `has_error`, `link_down`, `starting`, `fault`; the remote factory adds `machine` and `machines`). It serves `ACTIONS` unchanged: the lists, `REMOVE_QUEUED_ORDER` and `ABORT_CLOUD_AGENT` (one `CLOUDFINISHED` entry, `cancelled` / `error`; the back-end stops the run), `DISMISS_COMPLETED_ORDER` (this board only; nothing is written), and the remote factory's `select_available_remote`. View inputs: `set_max_depth` and, on the remote factory, `choose_remote` (the dropdown).
- **The target machine** is model state and the `MACHINE` parameter. `select_available_remote` and `choose_remote` write `CLOUDTARGET:<member_id>` at once, and every poll re-asserts it, as the board always did. The remote queue is shown in the back-end's `CLOUDQUEUE:<member_id>` order.
- **The poll.** On a runner the model polls itself: a timer every `POLL_INTERVAL_SEC` (1.5 s) takes a snapshot on the loop, reads Redis on a worker (`submit`) and applies the result on the loop; nothing waits for a view.
- **Not an `address_sink`.** The back-end owns `WORK:<member_id>`; a model subscriber would be counted by `PUBLISH` and hide a dead back-end. The runner leaves that channel to the back-end (`tests/test_factory_models.py` checks `PUBSUB NUMSUB`).
- **Back-ends declared.** `backends = ("CursorCloudFactory",)` with no launch parameter, and `("CursorRemoteFactory",)` with `backend_parameter_names = ("MACHINE",)` (sent only when it is set, as `FeSpec.backend_parameters` does). The runner `ensure`s them with `MEMBER_ID` added: what `LAUNCHREQUEST` sends today. `FeSpec.backends` / `backend_parameters` read the same declarations.
- The runner requests each factory back-end from the Supervisor. A view switch only detaches the viewer. Reloading a graph retains its existing factory back-end for a member with the same endpoint and identity, so that back-end can finish following its live orders.

## IssueBuilder and VisionBoard

#503.

### IssueBuilder

`issue_builder_model.IssueBuilderModel` (no Dear PyGui) holds the filing flow; `issue_builder_app` is its `ModelView`.

- **State.** `draft` (the `DRAFT` parameter), `model`, `lamp` (`idle` / `working` / `good` / `bad`), `note`, `tip` (the lamp's tooltip, computed in the model), `photos` (a count), `pending`, `shown`. Pasted image bytes are model memory, not state.
- **Parameters.** `DRAFT`, `MODEL`, `PENDING`, `SETTLED`, kept in step with what is shown so Capture saves them. `PENDING` / `SETTLED` are written only while the draft is the text that was filed or failed: an edit since is a new draft with no retry. `on_parameters` takes all four from a design command.
- **Public action.** `FILE_ISSUE` (`file_issue`), unchanged. View inputs: `set_draft(text, rewrap?)` (each edit of the chat; `rewrap` marks the same text re-broken, so a settled text stays settled), `set_model(model)`, `add_photo(data, mime?)` (base64; `True` when kept). The chat's Ctrl+Enter sends `FILE_ISSUE`; Enter adds a line.
- **The filing** is one worker job (`ctx.port.submit`): the selected model writes the issue up (text only, no tools), photos are uploaded, the issue is opened on the `repo` input's repo. The REPO value is read at press time (`read("repo")`). The result settles the lamp on the loop. A failure keeps `pending`, so an unchanged Ctrl+Enter retries the same request; a success clears it, so the same text never opens a second issue. A stopped member opens nothing (`closed` is checked before the model runs, before the upload and before the issue is opened).
- The view sends draft edits and `FILE_ISSUE` in order on the action worker. The runner owns the filing operation.
- **A reload or runner restart** keeps `pending` / `shown` / `lamp` when the draft is still the one they belong to. A filing that was in flight comes back `bad` with the note `interrupted`: it may or may not have opened its issue, so nothing retries by itself.
- **View-only:** word wrap (`_wrap`, the visual-wrap flag), the clipboard read (`xclip` / `wl-paste`; the bytes then go to `add_photo`), the lamp's blink.

### VisionBoard

**Decision: no model; the view stays, and its parameters persist through design commands.**

- It has no pins, no actions (`API.md`: "the board is the interface") and no logic that runs while a graph runs. Nothing downstream reads it, and a runner would have nothing to host.
- Notes and containers are graph strings (`NOTES`, `CONTAINERS`), exactly what a design edit is. Modelling them as state would put every drag step through an action request and a member event (a Redis round trip each, at mouse rate), and state is not saved in the graph file, so the model would copy it into the parameters anyway. The camera (pan, zoom), a drag in progress, the open text editor and the armed frame button are view-local and stay in the view.
- A runner reports it `no_model` (reported, not fatal), keeps its `NOTES` / `CONTAINERS` as given and writes them back with the graph (`set_parameters` on a `no_model` member keeps the strings, "Design commands").
- **Since #504** the commit points (a sticky placed, a drag released, an edit ended, a frame drawn) send a `set_parameters` design command carrying the new `NOTES` / `CONTAINERS` to the viewed runner (only when they changed, so a pan sends nothing); the runner writes them into the graph file.
- The entry module loads its view lazily and has no `get_model_spec`, so a runner that imports it to look for one never loads Dear PyGui (`tests/test_issue_builder_model.py`).

---

## The runner process

`python -m samdesk_runtime.runner --graph <name>` (`samdesk_runtime.runner`: `process.main`, `GraphRunner`, `ModelCatalog`, `Liveness`). Started by the Supervisor as in "Lifecycle"; it refuses to start without `SAMDESK_RUNNER_ID` (it never makes up an id) or when `SAMDESK_GRAPH` names another graph. It puts the discovered node directories on `sys.path` (`apply_import_path`) and logs to stderr (the Supervisor appends it to `runner-<graph>.md`).

Start, in order: group `runner` on its three streams at `$`; the heartbeat thread (first beat at once, status `starting`); the graph file (`$SAMDESK_GRAPHS_ROOT/<name>.json`) read through `graph_file`; each member built (`no_model` and `error` are reported, never fatal), with `restore(state)` from a member hash a crashed runner left when its `node_name` matches (canonical names compared); cables seated; member hashes of members no longer in the graph deleted; models started; `RUNNER:STATE` and every member hash written; `ensure` sent; requests read; status `running`.

Threads: the loop (every model hook, publish, and request), the request reader (blocking `XREADGROUP`, deadline check, then hands the request to the loop), the heartbeat, one back-end worker, the scheduler's workers and pub/sub thread.

| Exit code | When |
|-----------|------|
| 0 | Control `stop` (after its reply), within 5 s |
| 1 | A signal (SIGTERM / SIGINT); member hashes kept |
| 2 | The graph file cannot be read or validated (an `error` event says why), or the environment is wrong |
| 3 | Redis unreachable for 20 s; member hashes kept |
| 4 | `SUPERVISOR:ALIVE` absent for 20 s; member hashes kept |

A runner that is asked to exit and has not within 4 s calls `os._exit` with the same code.

---

## Cables on the headless bus

`runner/kinds.py` is the one list of kinds; `samdesk_ui.cables.PIN_KINDS` is that tuple and `kinds_compatible` gives the same answers. The rule for a cable is unchanged: same kind at both ends, one cable per non-addressing input, an addressing pair once.

| Kind | Bus class | On the headless bus |
|------|-----------|---------------------|
| `signal`, `color`, `gate` | value | Latest number or RGB list. Brightness from `outputs` |
| `model`, `repo`, `target`, `command` | value | Latest string, broadcast to every sink |
| `folder` | value | A grant name, never a path; the sink resolves it where it runs (`resolve_folder`) |
| `json` | packet | `deliver` stores the packet (`event`, `delivery`, `body`) and calls `on_value` on each sink with its own copy. A packet with no `delivery` is dropped. A new cable does not replay the last packet; `read` returns it |
| `when` | when | `emit` calls `on_when` on each sink at once. Re-entry on the same output within one cascade is ignored, as today |
| `work_order`, `task`, `work`, `why` | address | No value. `dispatch(pin, contract)` posts one `WORK:<order_id>` hash per cabled sink and `PUBLISH`es it on `WORK:<sink member_id>` through `wire.work.dispatch_to_inputs`, the helper `samdesk_ui.cables.dispatch_to_connected_inputs` also calls, so both set `graphtype` (sink node name), `graph`, `output_id`, and `order_id` alike. `forward(pin, fields)` passes an arrived order on through `wire.work.forward_to_inputs` (the canvas: `forward_to_connected_inputs`), keeping its `order_id` ("Node model" above). `WorkUnrouted` / `WorkUndelivered` are raised as today |

Value semantics, replacing the canvas's per-frame polling: a write that changes the value calls `on_value` on every sink; a new cable calls it once with the current value (no call when the output has none yet); a cut cable calls it with `None`. Replacing an input's cable is not a cut: the sink gets the new output's value, or `None` when that output has none and the old one had a value. Values must be JSON-ready, because they are published in `outputs`; the bus stores them as they read back from JSON (a tuple becomes a list), and writing `None` clears the output.

Legacy kinds a saved graph may carry (`LEGACY_KINDS`, `canonical_kind`): `wildcard` and `poll` → `when`; `git` and `gh` → `repo`; `whatwhy` → `work_order`; `where` → `task`. Graph load rewrites them; `why` and `work` stay live kinds so old graphs load. Reading and validating a graph file is `samdesk_contracts.graph_file` (`read_graph_document`), which the canvas's `graph_model` and the runner both use. A saved cable end whose pin a model no longer declares seats on its replacement (`LEGACY_PIN_NAMES`, `seat_pin_name`: `why`/`whatwhy` → `work_order`, `where` → `task`, `wildcard`/`poll` → `when`, `git`/`gh` → `repo`), as the canvas seats it on a Dear PyGui pin. A cable the runner cannot seat stays in the file unchanged, and so does a member whose id the protocol refuses.

The cable multiplexer's parked pins (`live=False`, `samdesk_ui.mux`): a parked pin is still declared, and the runner refuses a cable to it as the canvas does (`conflict`, "... is a parked multiplexer output"). `PinSpec.live` is the position a fresh drop parks (Issue Selector declares `command` and `target` out with `live=False`); which position is live at run time is the model's answer to `NodeModel.pin_live(pin, role)` (Issue Selector: its `MUX` parameter). `HeadlessBus.connect` asks it for both ends. A step of the ring is a design change: the canvas cuts that position's cables (today in the canvas, from wave 4 as `disconnect` design commands) and then tells the model (`set_mode`). The runner does not cut cables by itself when a model's live position changes.

## Existing wire contracts

None of these change. Who touches them after the cutover:

| Contract | Module | On the headless bus |
|----------|--------|---------------------|
| `WORK:<order_id>` hash + `PUBLISH WORK:<input_id>` | `wire.work` | Addressing cables (above). Senders are models (Issue Selector, Merge Resolver, Work Stage with `emit_work`; Task Stage and Switch with `forward_work`, which keeps the order's `order_id`). Listeners are `address_sink` models (Task Stage, Switch) or back-ends (factories). The hash, the channel, `fixes_pr`, and the "orphan hash is kept" rule are as in [README.md](README.md#work-delivery) |
| `CLOUDRUN:<agent_id>`, `CLOUDFINISHED`, `CLOUDSETTLED:*` | `wire.cloud` | Written by the factory back-ends, unchanged. Read by the factory models (queued / running / completed lists), not by a view. The models write `CLOUDFINISHED` only for a remove or an abort ("Factories") |
| `REMOTERUN:*`, `CLOUDQUEUE:<input_id>`, `CLOUDMACHINES`, `CLOUDTARGET:<input_id>` | `wire.remote` | Same. The target-machine choice is a model input that writes `CLOUDTARGET` |
| `CLAUDECLOUDRUN:*`, `CLAUDECLOUD:CONFIG`, `CLAUDECLOUD:LASTERROR`, `CLAUDECLOUD:REASON:*` | `wire.claude_cloud` | Written by ClaudeCloudManager (#556). The run hash is the session id's; outcomes are the shared `CLOUDSETTLED` / `CLOUDFINISHED`. `CLAUDECLOUD:CONFIG` is written only by its `setup` command |
| Claims | `wire.claims` | Read by board models on a worker (`submit`) |
| Status vocabulary | `wire.factory` | Unchanged |
| JSON packet | `json_cable` | The `json` cable (above). The Webhook model watches the delivery log |
| `SUPERVISOR:LAUNCHREQUEST` / `KILLREQUEST`, `RUNNINGNODES`, `NODEEXIT` | `supervisor_client` | The Supervisor maintains its process registry. Graph runners request back-ends via `RUNNER:BACKEND`. Viewing a graph sends no process request. |
| `NODEHB:*`, `NODE:SHUTDOWN*` | `node_runtime` | Back-ends unchanged. Runners use `RUNNER:HB:<graph>` instead |
| `AGENTTRACE`, `AGENTLOG`, `TRACEMETA` (db 1) | `trace` | Unchanged |
| Engine pub/sub (`ENGINE:STATUS`, `CANVAS:SELECTED`, `CANVAS:GRAPH`, `CANVAS:VIEW`) | `pubsub` | In-process to the canvas, not Redis. Since #504 `CANVAS:GRAPH` fires on a view switch and on every `design` event that changed the board |

---

## Decisions for owner review

1. **Five request streams, split by writer.** Lifecycle and design (human), action (operator), backend (runner), control (Supervisor). Enforcement later is a key-pattern rule per stream.
2. **One reply stream per request** (`RUNNER:REPLY:<id>`, read from `0`, 60 s TTL). No shared inbox, so no race and no filtering.
3. **Deadlines on the Redis clock** (entry id + `timeout_ms` against `TIME`), and an expired request is never executed. A timeout means "unknown", and actions are never retried.
4. **Back-ends follow the running set, not the runner process.** Stop stops them; reload and a runner crash keep them; the view never matters.
5. **Design commands persist at once** (atomic write per command); `save` captures model parameters.
6. **Member snapshots carry full state** and events repeat them, so attaching is "cursor, snapshot, tail" with no sequence numbers.
7. **Actions reuse the existing `ACTIONS` declarations**; view-only inputs are a separate, non-public list.
8. **One list of cable kinds in contracts**, imported by `samdesk_ui.cables`.

Open questions, decided here as stated but worth a look:

- Graphs copied with *save as* share member ids and so `WORK:<member_id>` channels. Running both at once is refused at `ensure` (`conflict`). Giving a copy fresh ids is a separate change.
- Member state is restored after a runner crash from Redis, but not across an Engine restart (Redis has no persistence, and start-up cleanup clears the member hashes).
