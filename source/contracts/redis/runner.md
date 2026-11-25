# Runner Redis protocol

One OS process runs each graph (`python -m samdesk_runtime.runner --graph <name>`). The canvas is a viewer of that process. Redis is the only protocol between the Engine's Supervisor, the runner, the runner's back-ends, and the viewer.

This family is version `1` (`PROTOCOL_VERSION` in `samdesk_contracts.runner`). Every stream entry and every hash carries `v`. A parser rejects any other value, including a missing one. Builders and parsers are `samdesk_contracts.runner`. They do not open a connection.

**Not in this protocol.** No Redis ACLs, no new Redis users, no append-only file, no RDB. A new container still starts an empty Redis. Who may write a stream is not checked here. Lifecycle, design, and operator actions are already on different streams, so that check can be added later without renaming keys. MCP is not part of this protocol.

**Unchanged.** `SUPERVISOR:LAUNCHREQUEST` / `KILLREQUEST` / `RUNNINGNODES` / `NODEHB`, `WORK:<order_id>` and `WORK:<input_id>`, `CLOUDRUN` / `REMOTERUN` / `CLOUDFINISHED` / `CLOUDSETTLED` / `CLOUDQUEUE` / `CLOUDTARGET` / `CLOUDMACHINES`, and the graph JSON document (`members`, `connections`). Old graphs still load. The runner does not write `SUPERVISOR:LAUNCHREQUEST`; that stream stays the canvas path until cutover.

Encoding matches the rest of the bus: `decode_responses=True`, every field a string, booleans only `"true"` / `"false"`, JSON objects and arrays in a single field, `""` for an unused optional. Unknown fields are a contract break. Stream ids are trimmed with `MAXLEN ~ 10000` (`RUNNER_STREAM_MAXLEN`).

A graph name in a key is the file stem (`game`, `mcp-demo`): one leading letter or digit, then letters, digits, `.`, `_`, or `-`, at most 64 characters. No colon, no slash, no `*`. A member id is the same shape, at most 128 characters (a UUID, or a test id such as `td-1`).

## Correlation and timeout

Lifecycle, control, back-end, design, and action commands are request/reply. Events, snapshots, and heartbeats are not.

| Field | Required | Notes |
|-------|----------|-------|
| `correlation_id` | yes, on a command and its reply | 8–64 characters: letters, digits, `_`, `-`. `new_correlation_id()` is a UUID4 hex. One id in flight per requester. |
| `timeout_ms` | yes, on a command | Integer milliseconds, `1` through `120000` (`MAX_TIMEOUT_MS`). No leading zero. |

The requester records `deadline = now_ms + timeout_ms` on its own clock (`deadline_ms`). It reads the family's reply stream and keeps the entry whose `correlation_id` matches. `reply_in_time(deadline, now_ms)` is true through the deadline and false after it. A late reply is ignored. The requester does not send the same id again. The responder writes exactly one reply. If it cannot finish in time it may reply `ok=false`, `error_code=timeout`; the requester has already stopped waiting, and that reply is the ignored late one.

There is no reply key and no pub/sub for these commands. A crashed requester leaves nothing to expire. A busy reply stream can trim an entry; the timeout covers that loss.

Defaults when a builder mints the id and the timeout: lifecycle and control and design and back-end `10000`, action `30000`.

An ok reply has `error_code=""` and `error=""`. A failed reply has `ok=false`, an `error_code` from the list below, and a short `error` that names what failed. No traceback, no secret, no host path.

| `error_code` | When |
|--------------|------|
| `invalid` | The command itself is refused (bad graph, bad op). |
| `not_running` | Reload or a runner-directed command, and no runner is up. |
| `unknown_member` | `member_id` is not in the graph. |
| `unknown_node` | `node_name` is not installed. The member may still be stored as an opaque record; this code is for a command that needed a model. |
| `unknown_action` | The member has no such action. |
| `bad_args` | The action's arguments do not match its `NodeAction`. |
| `incompatible` | A connect whose pins are different kinds, or whose roles are not out → in. |
| `failed` | The model or the process raised. |
| `timeout` | The responder gave up inside the deadline. |
| `redis_down` | The command could not be written or read. Nothing is queued offline. |

## Who writes what

| Key | Type | Writer | Reader |
|-----|------|--------|--------|
| `RUNNER:LIFECYCLE` | stream | canvas (a human start / stop / reload) | Supervisor, group `supervisor` |
| `RUNNER:LIFECYCLE:REPLY` | stream | Supervisor only | the requester |
| `RUNNER:CONTROL:<graph>` | stream | Supervisor | that graph's runner, group `runner` |
| `RUNNER:CONTROL:<graph>:REPLY` | stream | that runner | Supervisor |
| `RUNNER:BACKEND` | stream | a runner | Supervisor, group `supervisor` |
| `RUNNER:BACKEND:REPLY` | stream | Supervisor only | the runner |
| `RUNNER:DESIGN:<graph>` | stream | canvas | that runner, group `runner` |
| `RUNNER:DESIGN:<graph>:REPLY` | stream | that runner | the requester |
| `RUNNER:ACTION:<graph>` | stream | canvas, and later other operators | that runner, group `runner` |
| `RUNNER:ACTION:<graph>:REPLY` | stream | that runner | the requester |
| `RUNNER:EVENT:<graph>` | stream | that runner | the viewer |
| `RUNNER:GRAPH:<graph>` | hash | that runner; the Supervisor may mark `stopped` or `error` | the viewer |
| `RUNNER:MEMBER:<graph>:<member>` | hash | that runner | the viewer |
| `RUNNER:HB:<graph>` | hash, TTL 15 s | that runner | Supervisor |

Switching which graph the canvas draws is not a command. The viewer stops reading one event stream and starts reading another. Nothing starts or stops.

A heartbeat for a graph this Supervisor did not spawn is ignored. The same rule as `RUNNINGNODES`: nothing is adopted from an earlier Engine.

## RUNNER:LIFECYCLE

| Property | Value |
|----------|-------|
| Type | Stream |
| Key | `RUNNER:LIFECYCLE` |
| Consumer group | `supervisor` |
| Consumer | the Supervisor that holds the lock |
| Producers | the canvas |

### Fields

| Field | Required | Notes |
|-------|----------|-------|
| `v` | yes | `1` |
| `op` | yes | `start`, `stop`, or `reload` |
| `graph` | yes | file stem |
| `correlation_id` | yes | |
| `timeout_ms` | yes | |

`start` spawns `python -m samdesk_runtime.runner --graph <name>` when that graph is not already running. A second start does not spawn a second process.

`stop` stops that runner's process tree, then stops every back-end the Supervisor launched for that graph, including ones with a live factory run. The human stopped the graph.

`reload` is forwarded on `RUNNER:CONTROL:<graph>` when the runner is up. The Supervisor waits for the control reply inside the remaining timeout, then writes the lifecycle reply. No runner: the lifecycle reply is `ok=false`, `error_code=not_running`, and no control entry is written.

### Example

```text
XADD RUNNER:LIFECYCLE * v 1 op start graph game correlation_id a1b2c3d4e5f67890 timeout_ms 10000
```

## RUNNER:LIFECYCLE:REPLY

| Property | Value |
|----------|-------|
| Type | Stream |
| Key | `RUNNER:LIFECYCLE:REPLY` |
| Writer | Supervisor only |

### Fields

| Field | Required | Notes |
|-------|----------|-------|
| `v` | yes | `1` |
| `correlation_id` | yes | the command's id |
| `ok` | yes | `true` or `false` |
| `op` | yes | the command's op |
| `graph` | yes | |
| `status` | yes | see below |
| `pid` | yes | decimal process id, or `""` when `rejected` or `stopped` |
| `reason` | yes | `""`, `already_running`, or `already_stopped` |
| `error_code` | yes | `""` when ok |
| `error` | yes | `""` when ok |

| op | ok | status | reason |
|----|----|--------|--------|
| `start` | yes | `started` | `""` |
| `start` | yes | `already_running` | `already_running` |
| `stop` | yes | `stopped` | `""` or `already_stopped` |
| `reload` | yes | `reloaded` | `""` |
| any | no | `rejected` | `""` |

`started`, `already_running`, and `reloaded` carry the runner pid.

## RUNNER:CONTROL:\<graph\>

The Supervisor writes `reload` here. The runner is the only consumer. The runner re-imports models and rebuilds the bus. Back-ends follow the rules in [Back-end requests](#runnerbackend): same parameters stay, an unsettled back-end stays even when parameters differ, a settled back-end whose parameters differ is replaced.

### Fields

Same five fields as lifecycle, and `op` is only `reload`.

### Reply `RUNNER:CONTROL:<graph>:REPLY`

| Field | Required | Notes |
|-------|----------|-------|
| `v`, `correlation_id`, `ok`, `op`, `graph` | yes | `op` is `reload` |
| `status` | yes | `reloaded` or `rejected` |
| `error_code`, `error` | yes | empty when ok |

## RUNNER:BACKEND

| Property | Value |
|----------|-------|
| Type | Stream |
| Key | `RUNNER:BACKEND` |
| Consumer group | `supervisor` |
| Producers | graph runners |

The runner asks. The Supervisor owns the process. A runner never spawns a back-end and never writes `SUPERVISOR:LAUNCHREQUEST`. The Supervisor performs `ensure` with the same launch path it uses today (`BeSpec`, `SAMDESK_PARAMETERS`, `RUNNINGNODES:<unique_id>`, `NODEHB`). It copies `member_id` into that environment as `MEMBER_ID`. The `parameters` field on this stream stays the graph object only.

### Fields

| Field | Required | Notes |
|-------|----------|-------|
| `v` | yes | `1` |
| `op` | yes | `ensure` or `release` |
| `graph` | yes | |
| `member_id` | yes | |
| `node_endpoint` | yes | `BeSpec.name` |
| `parameters` | yes | JSON object of strings, or `""` when there are none. Same convention as `SUPERVISOR:LAUNCHREQUEST`. |
| `factory` | yes | `true` when this back-end writes `CLOUDRUN` or `REMOTERUN`. Otherwise `false`. |
| `correlation_id`, `timeout_ms` | yes | |

### Reply `RUNNER:BACKEND:REPLY`

| Field | Required | Notes |
|-------|----------|-------|
| `v`, `correlation_id`, `ok`, `op`, `graph`, `member_id`, `node_endpoint` | yes | |
| `unique_id` | yes | the `RUNNINGNODES` id when `running` or `kept`; `""` allowed when `released` or `rejected` |
| `status` | yes | `running`, `kept`, `released`, or `rejected` |
| `reason` | yes | see below |
| `error_code`, `error` | yes | empty when ok |

| op | status | reason |
|----|--------|--------|
| `ensure` | `running` | `""` (launched) or `replaced` (old process stopped, new one launched) |
| `ensure` | `kept` | `parameters_match` or `unsettled` |
| `release` | `released` | `""` or `already_stopped` |
| `release` | `kept` | `unsettled` |
| either | `rejected` | `""`, and `ok=false` |

`ensure` when `(node_endpoint, member_id)` is already live with the same parameters: `kept` / `parameters_match`. Different parameters and the member is settled: replace. Different parameters and the member is unsettled: `kept` / `unsettled`. The live run is not killed to apply a parameter edit.

`release` is how a runner drops a member (the member was removed, or reload dropped a settled back-end). An unsettled member stays. The design command that asked for the removal then fails and the member stays in the graph until the run is finished.

### When a back-end is unsettled

`member_is_unsettled` is the rule. It reads hashes that already exist. It does not add fields to them.

- `CLOUDQUEUE:<member_id>` has any order id, or
- a `WORK` hash whose `input_id` is this member shares its `order_id` with a `CLOUDRUN` or `REMOTERUN` hash that `run_is_live` accepts.

`run_is_live` is true when `status` is `queued` or `running`, or when `cancel_pending` is one of `1`, `true`, `yes`, `y`, `on` (the same truthy set the wire helpers use). A terminal status with `cancel_pending` set is still live: the run is still billing. A `WORK` hash with no live run is not unsettled. A leftover hash does not start work.

The join needs the `WORK` hash. Factories already leave that hash in place. Deleting it while the run hash is live makes the run unattributable. `unattributable_live_order_ids` lists live runs whose `order_id` is on no `WORK` hash. On a **crash** reap, while that list is non-empty, the Supervisor keeps back-ends it recorded with `factory=true` and still releases the others. Those kept processes stay in the Supervisor's table. An untracked process is an orphan; a kept factory back-end is not.

`settled` on the member snapshot is a hint for the view. The reap decision does not read it.

| Cause | Back-ends |
|-------|-----------|
| Viewer switches graph | no message, nothing is released |
| `release` from the runner, or the runner's heartbeat is gone (crash) | unsettled members stay; the unattributable-run rule above can keep `factory=true` back-ends; every other member back-end of that graph is stopped |
| Lifecycle `stop` | every back-end of that graph is stopped, settled or not |
| Engine shutdown | every runner and every back-end is stopped, as today. The unsettled exception does not outlive the Engine |

Engine shutdown is not a reap. Runners and back-ends are children of the Engine and die with it.

## RUNNER:HB:\<graph\>

| Property | Value |
|----------|-------|
| Type | Hash |
| Key | `RUNNER:HB:<graph>` |
| TTL | 15 s (`RUNNER_HEARTBEAT_TTL_SEC`), refreshed every 5 s (`RUNNER_HEARTBEAT_INTERVAL_SEC`) |
| Writer | the runner |
| Reader | Supervisor |

Same rhythm as `NODEHB`. The writer `HSET`s and then `EXPIRE`s the key. A clean stop `DEL`s it. A missing key means the runner is gone. A Redis error is not a missing key: the Supervisor does not reap while it cannot read.

### Fields

| Field | Required | Notes |
|-------|----------|-------|
| `v` | yes | `1` |
| `graph` | yes | |
| `pid` | yes | the runner process |
| `status` | yes | `running`, `reloading`, or `stopping` |
| `beat_at` | yes | ISO-8601, `Z` or a numeric offset |

## RUNNER:GRAPH:\<graph\>

| Property | Value |
|----------|-------|
| Type | Hash |
| Key | `RUNNER:GRAPH:<graph>` |
| Writer | the runner; the Supervisor overwrites `status` on a death or a clean stop |
| Reader | the viewer |

No TTL. A new runner overwrites the hash on start. A crash leaves `status=error`, `error=heartbeat lost`. A clean stop leaves `status=stopped`, `error=""`.

### Fields

| Field | Required | Notes |
|-------|----------|-------|
| `v` | yes | `1` |
| `graph` | yes | |
| `status` | yes | `starting`, `running`, `reloading`, `stopping`, `stopped`, `error` |
| `pid` | yes | required while `running`, `reloading`, or `stopping`; `""` allowed for `starting`, `stopped`, `error` |
| `started_at` | yes | ISO-8601 |
| `updated_at` | yes | ISO-8601 |
| `member_ids` | yes | JSON array of member ids, no duplicates |
| `error` | yes | non-empty only when `status` is `error` |

`running`, `reloading`, and `stopping` require a pid. `starting` may not have one yet.

## RUNNER:MEMBER:\<graph\>:\<member\>

| Property | Value |
|----------|-------|
| Type | Hash |
| Key | `RUNNER:MEMBER:<graph>:<member_id>` |
| Writer | the runner |
| Reader | the viewer |

Deleted when the member leaves the graph or the runner stops cleanly. A crash leaves the hash until the next start overwrites it.

### Fields

| Field | Required | Notes |
|-------|----------|-------|
| `v` | yes | `1` |
| `graph`, `member_id`, `node_name` | yes | `node_name` is the catalog id |
| `nickname` | yes | may be `""` |
| `updated_at` | yes | ISO-8601 |
| `state` | yes | JSON object from `NodeModel.state()`. The face. No secrets, no host paths, no logs. |
| `parameters` | yes | JSON object of the graph parameters currently applied. String values. |
| `error` | yes | last model error, or `""` |
| `settled` | yes | `true` or `false`. Advisory. The reap rule does not read it. |

A member whose node has no model yet is still listed. `error` is `no model` and `state` is `{}`. That is not a fatal load. Opaque members from a graph file stay in the file and are not given a snapshot until a model exists.

## RUNNER:EVENT:\<graph\>

| Property | Value |
|----------|-------|
| Type | Stream |
| Key | `RUNNER:EVENT:<graph>` |
| Writer | the runner |
| Reader | the viewer, after it has read the hashes |

`XADD` with `MAXLEN ~ 10000`. The hash is the picture. The event is the wake-up. `seq` is a decimal integer, `0` or more, increasing by one per graph. The viewer refetches the member hash on `state` rather than trusting a second copy of the whole face.

### Fields

| Field | Required | Notes |
|-------|----------|-------|
| `v` | yes | `1` |
| `graph` | yes | |
| `member_id` | yes | `""` for a graph-level event |
| `kind` | yes | `state`, `value`, `when`, `address`, `error`, `lifecycle` |
| `pin` | yes | `""` unless `value`, `when`, or `address` |
| `payload` | yes | JSON object, shape below |
| `ts` | yes | ISO-8601 |
| `seq` | yes | |
| `correlation_id` | yes | `""`, or the command id when the event is about one |

| kind | payload |
|------|---------|
| `state` | `{}`, or `{"status": "<graph status>"}` when `member_id` is empty. The viewer refetches the hash. |
| `value` | `{"kind": "<live value kind>", "value": <json>}`. `kind` is already canonical (`repo`, not `gh`). `value` passes `validate_pin_value`. |
| `when` | `{}`. `pin` is the output that pulsed. |
| `address` | `{"order_id": "...", "input_id": "..."}`. The `WORK` body stays on `WORK:<order_id>`. |
| `error` | `{"error_code": "...", "error": "..."}`. |
| `lifecycle` | `{"op": "start\|stop\|reload", "status": "..."}`. |

`value`, `when`, and `address` require `member_id` and `pin`.

## RUNNER:ACTION:\<graph\>

Operator calls. A click, a public method. Not a design edit and not a lifecycle command.

### Fields

| Field | Required | Notes |
|-------|----------|-------|
| `v` | yes | `1` |
| `correlation_id`, `timeout_ms` | yes | |
| `graph`, `member_id` | yes | |
| `action` | yes | the `NodeAction` name. The runner matches case-insensitively (`find_action`). |
| `args` | yes | JSON object. Checked with `NodeAction.check_args` before the call. |

### Reply `RUNNER:ACTION:<graph>:REPLY`

| Field | Required | Notes |
|-------|----------|-------|
| `v`, `correlation_id`, `ok`, `graph`, `member_id`, `action` | yes | |
| `result` | yes | JSON value. `null` when the call returns nothing, and `null` whenever `ok` is false. |
| `error_code`, `error` | yes | empty when ok |

The call is `NodeAction` resolved as `fn(model, **kwargs)`. The first argument is the model, not a Dear PyGui tag. Front-end functions that still take `tag_prefix` stay on the canvas until that node is split. See [Node model](#node-model).

### Example

```text
XADD RUNNER:ACTION:game * v 1 correlation_id abcdef0123456789 timeout_ms 30000 graph game member_id td-1 action send_ticket args {"ticket_id":"12"}
```

## RUNNER:DESIGN:\<graph\>

Human edits: the shape of the graph. Separate stream from `RUNNER:ACTION` and from `RUNNER:LIFECYCLE`.

The runner applies the edit to the live bus and writes the graph file with the same atomic replace the canvas uses (`*.tmp` then `replace`). The document stays `{"members", "connections"}`. A member is still `member_id`, `type: "samdesk"`, `nickname`, `node_name`, `position` (a pair of numbers), `parameters`, and `data`. A cable is still `{src, dst, kind}` with ends `{member_id, name, role}`. This command is not a new file format.

A legacy `kind` is stored as the live kind (`whatwhy` becomes `work_order`, `where` becomes `task`, `git` and `gh` become `repo`, `wildcard` and `poll` become `when`). Kind `why` stays `why`. Pin names are not rewritten in the message. The runner seats a saved name with `resolve_pin_name` when the model does not declare the old pin and does declare the replacement. That is the same rule as the canvas, which keeps the pin when the old attribute is still on the node.

### Common fields

`v`, `op`, `graph`, `correlation_id`, `timeout_ms`.

| op | other fields |
|----|----------------|
| `add_member` | `member_id` (may be `""`; the runner assigns a UUID4 and the reply echoes it), `node_name`, `nickname` (`""` becomes `node_name`), `position` (JSON pair of finite numbers), `parameters` (JSON object), `data` (JSON object; `width` and `height`, when present, are numbers) |
| `remove_member` | `member_id`. If the back-end `release` comes back `kept` / `unsettled`, the command fails and the member stays. |
| `connect` | `src_member`, `src_pin`, `dst_member`, `dst_pin`, `kind`. One kind for the cable, matching the file. Roles are out → in. Kinds must be the same live kind. |
| `disconnect` | `src_member`, `src_pin`, `dst_member`, `dst_pin`. The pair identifies the cable. |
| `set_parameters` | `member_id`, `parameters` (JSON object of strings; replaces the member's parameter object). Unknown names are dropped against the model's declared list. |
| `save` | none. The runner reads `parameter_values()` from each model and writes the file. |

An unknown `node_name` is stored, not fatal, the same way a graph load keeps an opaque member. The member snapshot says `no model`.

### Reply `RUNNER:DESIGN:<graph>:REPLY`

| Field | Required | Notes |
|-------|----------|-------|
| `v`, `correlation_id`, `ok`, `op`, `graph` | yes | |
| `member_id` | yes | the stored id for `add_member` (required when ok); the member for `remove_member` and `set_parameters`; `""` for `connect`, `disconnect`, and `save` |
| `error_code`, `error` | yes | empty when ok |

## Cables on the headless bus

`samdesk_contracts.runner.cables` is the kind list. `samdesk_ui.cables` imports `PIN_KINDS`, `ADDRESSING_KINDS`, and `kinds_compatible` from there. Graph load calls `canonical_kind`. The canvas and the MCP workspace seat old pin names with `LEGACY_PIN_NAMES`. There is not a second copy.

`kinds_compatible` is unchanged: both ends name the same live kind. A legacy spelling is not compatible until it has been rewritten.

| Bus class | Kinds | What the runner does | Redis |
|-----------|-------|----------------------|-------|
| `value` | `signal`, `color`, `gate`, `model`, `repo`, `target`, `command`, `folder`, `json` | `emit_value` stores the latest value and calls `on_value` on each cabled input. | Not a Redis pub/sub. The viewer sees the value in the member `state` and in a `value` event. |
| `when` | `when` | `emit_when` calls `on_when` on each cabled input. Nothing is stored. | A `when` event. Not a Redis pub/sub. |
| `address` | `work`, `why`, `work_order`, `task` | `emit_address` stringifies with `stringify_work`. The bus calls `dispatch_work` for each cabled input member. The sink's runner, subscribed to `address_channel(member_id)`, calls `on_address(pin, fields)`. | `WORK:<order_id>` hash, then `PUBLISH` on `WORK:<input_id>`. Unchanged. `WorkUndelivered` is unchanged. |

Value shapes (`validate_pin_value`):

| Kind | Value |
|------|-------|
| `signal`, `gate` | a finite number. `gate` is on when the value is greater than `0.5`, the same test the canvas paints. |
| `color` | three finite numbers. Not clamped. |
| `model`, `repo`, `target`, `command` | a string. `""` is an unlit cable. |
| `folder` | a grant name (`is_folder_name`) or `""`. Never a path. |
| `json` | an object with string `event`, string `delivery`, and a JSON `body`. The same three keys as `samdesk_contracts.json_cable`. |

`on_value` runs on every write, including a json packet. The bus also keeps the latest packet. `connected_json` still treats a missing `delivery` as no packet; an empty `delivery` is allowed on the wire so a source can clear the face.

A back-end that still subscribes to `WORK:<member id>` itself must not be subscribed by the runner as well. One consumer. During migration the runner subscribes for models, and a back-end keeps its own subscription only when no model is also listening.

Factory registries stay where they are. The runner does not wrap `CLOUDRUN`, `REMOTERUN`, `CLOUDFINISHED`, `CLOUDSETTLED`, `CLOUDQUEUE`, `CLOUDTARGET`, or `CLOUDMACHINES`.

## Node model

The Python contract is the docstring and classes in `samdesk_contracts.runner.model`. It is pure. The summary a viewer needs:

| | |
|--|--|
| `state() -> dict` | JSON object. Published as the member hash field `state`. |
| `restore(dict)` | Load that object. Not used by the view. |
| `on_value(pin, value)` | Value cable in. |
| `on_when(pin)` | `when` cable in. |
| `on_address(pin, fields)` | `WORK` fields for an addressing input. |
| `tick(dt)` | Only if the class sets `wants_tick = True`. About 10 Hz. `dt` is seconds. |
| `actions` | `NodeAction` rows. `perform(name, args)` checks them and calls `fn(model, **kwargs)`. |
| `emit_value` / `emit_when` / `emit_address` | Output helpers. They fail until `bind_bus`. |

Class attributes declare the node: `node_name`, `pins` (`PinSpec`, live kinds only), `parameters` (env-var-shaped names), `backends` (endpoint names, empty when there is no back-end), `summary`, `wants_tick`, `factory`. `spec_from_model(cls)` checks that declaration. The node's `get_model_spec()` returns it. The runner discovers that function beside `get_fe_spec`; this wave does not walk the catalog.

`parameter_values()` is the graph parameters, separate from `state()`. `replace_parameters` installs a `set_parameters` command. Parameters are saved in the graph file. `state()` is not.

A view binds only through `view_state`. Pass a model (in-process tests), a `MemberSnapshot`, or the raw hash. The result is a copy of the state object. The view does not import the model to draw, and it does not call `on_*` or `emit_*`. Clicks are action commands. Edits are design commands.

## graphs/RUNNING

Not a graph file. The Supervisor writes `graphs/RUNNING` (or under `SAMDESK_GRAPHS_ROOT`) when a `start` has succeeded and when a `stop` has finished. The contents are a JSON array of graph stems, in start order, no duplicates:

```json
[
  "game",
  "samdesk"
]
```

`running_set_document` / `parse_running_set` are that file. Boot starts each name through the lifecycle path. The viewer being open is not an entry. Engine shutdown does not by itself delete the file: the next Engine starts those graphs again. A `stop` removes the name first.

## Redis down

A runner that cannot reach Redis logs `Redis down` and exits non-zero. It does not keep running without the bus. The Supervisor logs the same when its own client fails, and it does not treat that failure as a dead runner. The canvas reports it on the status line the way it already reports a dead Supervisor. No new key carries the outage.

## What a later wave implements

This file and `samdesk_contracts.runner` are the contract. They do not spawn a runner, do not subscribe, and do not change a node. The runtime (`samdesk_runtime`) is the consumer of `NodeModel`, `ModelBus`, and these messages. The Supervisor grows a second process type that consumes `RUNNER:LIFECYCLE` and `RUNNER:BACKEND`. The canvas, later, is the viewer that reads the hashes and the event stream.
