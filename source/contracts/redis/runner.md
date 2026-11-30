# Graph runner protocol

Version **1** (`v` = `"1"`). Builders and parsers live in `samdesk_contracts.runner`. This file is the design they implement.

Nothing in this repository writes these keys yet. The Supervisor, the canvas, and the back-ends keep using the keys they use today. A later wave is what first `XADD`s `RUNNER:LIFECYCLE`.

Redis is the only protocol between processes: the canvas, one runner per graph, the Supervisor inside the Engine, and the back-ends the Supervisor starts. Cables between members of one graph are not Redis. They move inside the runner, on the headless bus below.

This project does not turn on Redis persistence and does not install Redis ACLs. Streams for lifecycle and design are separate from streams for operator actions so a later project can limit who writes them without changing a field. The table at the end names those writers. It is not an ACL.

The graph file stays `{"members": {...}, "connections": [...]}`. Old graphs load. `WORK:`, `CLOUDRUN:`, and the other factory keys below are not renamed or wrapped.

The Supervisor is the lifecycle manager. There is no second component for that. A view switching graphs sends nothing: it does not start or stop a runner.

## Encoding

Bus database 0, the same `REDIS_URL` as the rest of the bus. `decode_responses=True`. Every field value is a string. Booleans are `"true"` / `"false"`. An unused field is `""`. JSON is compact, keys sorted, and non-finite numbers are rejected (`samdesk_contracts.runner.dumps`). A JSON field longer than 262144 characters is `not_json`.

Every message carries `v`. `"1"` is the only accepted value. A missing or different `v` is a hard error (`bad_message`); the consumer does not guess.

Names:

| Name | Shape | Notes |
|------|--------|--------|
| graph | `[A-Za-z0-9][A-Za-z0-9_.-]{0,127}` | File stem. No slash, no colon, no `..`. |
| member id, unique id | same shape | A graph id and a member id contain no colon, so `RUNNER:STATE:<graph>:<member>` splits in one place. |
| correlation id | that shape, at least 8 characters | `new_correlation_id()` is 32 hex characters. |
| pin, node, action | `[A-Za-z_][A-Za-z0-9_]{0,63}` | Action names keep the `API.md` spelling. |
| parameter name | `[A-Z][A-Z0-9_]{0,63}` | Same shape as `parameters.yaml`. Values are strings, at most 4096 characters. |
| error code | `[a-z][a-z0-9_]{0,63}` | A token. A sentence is rejected. A token this version does not list is still accepted. |
| timestamp | aware ISO-8601 | `utc_now()` writes `YYYY-MM-DDTHH:MM:SS+00:00`. |
| pid | `[1-9][0-9]{0,9}` | Required while the process is running, reloading, or stopping. Empty is allowed for `starting`, and on the graph hash for `stopped` and `error`. |

`reply_to` on every request is exactly `RUNNER:REPLY:<correlation_id>`. Anything else is `bad_message`.

## Request and reply

The caller generates a correlation id, `XADD`s the request, then `XREAD BLOCK` on `RUNNER:REPLY:<correlation_id>` for `block_ms(timeout)` milliseconds. `0` is not a timeout (it would wait forever) and `block_ms` refuses it.

| Family | Stream the caller writes | Who answers | Block |
|--------|--------------------------|-------------|-------|
| lifecycle | `RUNNER:LIFECYCLE` | Supervisor | 30 s |
| control | `RUNNER:CONTROL:<graph>` | runner | 30 s |
| backend | `RUNNER:BACKEND` | Supervisor | 15 s |
| design | `RUNNER:DESIGN:<graph>` | runner | 5 s |
| action | `RUNNER:ACTION:<graph>` | runner | 30 s |

One reply is one stream entry:

| Field | Meaning |
|-------|---------|
| `v` | `"1"` |
| `correlation_id` | the request's id |
| `graph` | graph stem |
| `op` | the request's `op` |
| `ok` | `"true"` or `"false"` |
| `error` | a token when `ok` is false, else `""` |
| `detail` | one line, at most 500 characters, else `""` |
| `result` | JSON, or `""` when the reply carries no result. JSON `null` is a result of null, which is different from `""`. |

The reply key expires 60 seconds after the reply is written (`REPLY_TTL_SEC`). A restart drops it. There is no other copy.

When the block ends with no entry, the caller's result is `ok` false, `error` `timeout`, `detail` `no reply before the deadline`. The command may still be applied. A retry uses the same correlation id.

Idempotency is the consumer's process memory (`ReplyMemory`), for 120 seconds from the first time that id is seen. It is not a Redis key, and a replay does not extend the 120 seconds.

- Same id, same canonical body (every string field, keys sorted), still in flight: wait. Do not run it twice.
- Same id, same body, already answered: send the stored reply again.
- Same id, different body: reply `correlation_conflict` and do not run it.
- The row expired, including a row that never finished: the retry may run again. That is the double-run window. Keep the action timeout (30 s) inside the memory window (120 s).

A consumer acknowledges its stream entry after the reply is written. It reads its pending entries before new ones. `XADD` uses approximate `MAXLEN`.

These ops succeed even when the id was forgotten, because doing them again is the same as doing them once: `start` of a graph that is running, `stop` of a graph that is stopped, `launch` with the same endpoint, member, and parameters, `remove_member` of a member that is gone, `disconnect` of a cable that is gone, `save`. `set_parameters`, `add_member`, `connect`, and actions are not in that set: a forgotten id can apply them twice, which is why the memory window is longer than the timeout.

## Keys

| Key | Type | MAXLEN / TTL | Consumer group |
|-----|------|--------------|----------------|
| `RUNNER:LIFECYCLE` | stream | ~ 1000 | `supervisor` |
| `RUNNER:CONTROL:<graph>` | stream | ~ 1000 | `runner`, consumer name `runner` |
| `RUNNER:BACKEND` | stream | ~ 10000 | `supervisor` |
| `RUNNER:DESIGN:<graph>` | stream | ~ 1000 | `runner`, consumer name `runner` |
| `RUNNER:ACTION:<graph>` | stream | ~ 1000 | `runner`, consumer name `runner` |
| `RUNNER:REPLY:<correlation_id>` | stream | one entry, then `EXPIRE` 60 s | none. The caller `XREAD`s it. |
| `RUNNER:STATE:<graph>` | hash | none | the graph snapshot |
| `RUNNER:STATE:<graph>:<member_id>` | hash | none | one member |
| `RUNNER:EVENT:<graph>` | stream | ~ 1000 | none. Viewers `XREAD` from `$`. |
| `RUNNER:ERROR:<graph>` | stream | ~ 1000 | none. The runner and the Supervisor both `XADD`. |
| `RUNNER:HB:<graph>` | hash | `EXPIRE` 15 s, refreshed every 5 s | runner heartbeat |

Group name `supervisor` means one group per stream, the same way `SUPERVISOR:LAUNCHREQUEST` has its own group named `supervisor`. It is not one group shared across keys.

`graphs/RUNNING` is a file, not a Redis key: `{"graphs": ["ark"]}`. Stems only, no `.json`. `start` appends a stem that is absent. `stop` removes it. `reload` does not change it. The Engine reads it at boot and starts those graphs.

## Lifecycle

`RUNNER:LIFECYCLE` fields: `v`, `op`, `graph`, `correlation_id`, `reply_to`. `op` is `start`, `stop`, or `reload`. The canvas (a person designing) writes it. The runner may not exist, so the stream is global and the Supervisor is the only consumer.

On `start`:

1. If that graph's runner is already up, reply `ok` and keep the process.
2. Otherwise spawn `python -m samdesk_runtime.runner --graph <stem>`. The package does not exist yet; the argv is the contract the later wave implements.
3. Append the stem to `graphs/RUNNING` by writing a temp file beside it and replacing, the same way graph files are saved.
4. Reply `ok`. The reply's `result` is `{"pid": "<pid>"}` when a process was started, and `{"kept": true}` when one was already there.

On `stop`:

1. If the runner is not up, reply `ok`.
2. `XADD` `RUNNER:CONTROL:<graph>` with `op` `stop`, and block 30 s for the runner's reply.
3. After 3 s from that control message (`STOP_GRACE_SEC`), tree-kill whatever of that process is still alive. Same tree kill the Supervisor already uses for a back-end: Job Object on Windows, process group on POSIX.
4. Stop every back-end of that graph, including a factory back-end with unsettled runs. An explicit stop ends the work.
5. Delete `RUNNER:HB:<graph>` and every `RUNNER:STATE:<graph>:<member_id>`. `HSET` `RUNNER:STATE:<graph>` to `status` `stopped` with an empty pid.
6. Remove the stem from `graphs/RUNNING`. Reply `ok`.

On `reload`:

1. If the runner is not up, reply `not_running`. Reload does not start a graph.
2. `XADD` `RUNNER:CONTROL:<graph>` with `op` `reload`. Do not kill the process. The runner re-imports models and rebuilds the graph in process, and the back-ends it already has stay up, including unsettled factory runs.
3. `graphs/RUNNING` is unchanged. Reply `ok`, or `reload_failed` with the runner's detail.

Control fields are the same five as lifecycle, and `op` is only `reload` or `stop`.

Back-ends when the runner dies without a `stop` (heartbeat missing for 20 s, `HEARTBEAT_GRACE_SEC`):

- Reap the runner process.
- Reap that graph's back-ends except a member that still has unsettled factory work.
- Unsettled means `CLOUDQUEUE:<member_id>` is non-empty, or a `CLOUDRUN:` / `REMOTERUN:` hash is still open and its `WORK:<order_id>` names this member. Open means `status` `queued` or `running`, or `cancel_pending` true. A `WORK:` hash with an empty `graph` counts; a hash whose `graph` is some other graph does not; a missing `WORK:` hash does not keep the back-end.
- Write `RUNNER:ERROR:<graph>` with `runner_lost` (a token a later Supervisor may use; this version accepts it) and set the graph hash to `status` `error`.

`factory_member_unsettled` is that rule as a pure function. Explicit `stop` does not call it. `reload` does not call it. Engine shutdown still kills every runner and every back-end, unsettled work included, which is the rule the Supervisor already has.

Launch never kills. To replace a back-end, `stop` it and `launch` it. The same endpoint, member, and parameters keep the existing process.

The runner's log file is `output/logs/<session>/runner-<graph>.md`, logger `samdesk.runner`.

## Back-end requests

`RUNNER:BACKEND` fields: the request header, plus `member_id`, `node_endpoint`, `unique_id`, `parameters`.

| `op` | `unique_id` | `parameters` |
|------|-------------|--------------|
| `launch` | `""`. The Supervisor allocates one and returns it. | JSON object, or `""` when empty. Same text `parameters_to_json` already puts in `SAMDESK_PARAMETERS`. |
| `stop` | the id `launch` returned | ignored |

The runner writes this stream. It does not `XADD` `SUPERVISOR:LAUNCHREQUEST` and it does not spawn. The canvas keeps writing `SUPERVISOR:LAUNCHREQUEST` until cutover.

The Supervisor copies `member_id` and `graph` onto the parameter object as `MEMBER_ID` and `GRAPH`, then launches the way it already launches. The singleton key becomes `(graph, node_endpoint, member_id)`. A launch whose parameters differ from the running process replies `parameters_differ` and keeps the process. A failed spawn replies `backend_failed`.

A successful `launch` reply has `result` `{"unique_id": "<id>", "kept": false}` or `{"unique_id": "<id>", "kept": true}` when the process was already the one this request describes.

## State

`RUNNER:STATE:<graph>` fields: `v`, `graph`, `status`, `updated_at`, `detail`, `members`, `pid`.

`status` is `starting`, `running`, `reloading`, `stopping`, `stopped`, or `error`. `members` is a JSON list of member ids, or `""` when the graph has none. `pid` is required for `running`, `reloading`, and `stopping`.

The runner writes this hash while it lives. After a stop has reaped the process, the Supervisor writes `stopped` and deletes the member hashes. Viewers read the hash. They do not subscribe to it.

`RUNNER:STATE:<graph>:<member_id>` fields: `v`, `graph`, `member_id`, `node_name`, `nickname`, `updated_at`, `state`, `parameters`, `detail`.

`parameters` uses the launch encoding: `""` when the member has none. `state` is a JSON object:

```json
{"model": {}, "outputs": {"branch": "dev"}, "when": {"go": "2026-11-30T15:00:00+00:00"}}
```

`model` is whatever `NodeModel.state()` returned, and it is the only object `restore` receives. `outputs` is the latest value per output pin. `when` is the last fire time per WHEN output. The runner owns `outputs` and `when`, so a model does not have to store cable brightness in order for a view to draw it.

## Events

`RUNNER:EVENT:<graph>` is a hint that the hash changed. A viewer `HGETALL`s the hash, then `XREAD`s the event stream from `$`. There is no consumer group. A missed event is recovered by reading the hash, which is authoritative.

Fields: `v`, `graph`, `kind`, `at`, `member_id`, `pin`, `payload`.

| `kind` | `member_id` | `pin` | `payload` |
|--------|-------------|-------|-----------|
| `state` | required | `""` | `{"updated_at": "<timestamp>"}` |
| `when` | required | required | `{"pin": "<pin>"}` |
| `value` | required | required | `{"pin": "<pin>"}` |
| `address` | required | required | `{"pin", "order_id", "input_id"}` |
| `error` | optional | `""` | `{"code", "detail"}` |
| `lifecycle` | optional | `""` | `{"status"}` and an optional `detail` |

Payloads do not carry the value, the packet, or the order body. Those stay in the member hash or in `WORK:<order_id>`.

## Actions

`RUNNER:ACTION:<graph>` is the operator stream. Fields: the request header with `op` `call`, plus `member_id`, `action`, `args`. `args` is a JSON object, `{}` when the call takes none.

The runner finds the member's `NodeAction`, checks `args`, and calls `fn("samdesk::<member_id>", **args)`. That is the same first argument a hosted front end passes today.

The reply's `result` is the return value when it is JSON. A return that is not JSON is `action_result` and the value is not published. An unknown action is `unknown_action`. Bad arguments are `bad_args`. Any other exception from the function is `action_failed`.

## Design

`RUNNER:DESIGN:<graph>` is how a person changes a running graph. It is not the action stream. Fields, always present:

`v`, `op`, `graph`, `correlation_id`, `reply_to`, `member_id`, `node_name`, `nickname`, `src_member`, `src_pin`, `dst_member`, `dst_pin`, `kind`, `parameters`, `position`, `width`, `height`.

`""` means this op does not use the field. `parameters` of `""` means the op carries no parameter object. `parameters` of `"{}"` means an empty object. `set_parameters` requires an object, and `"{}"` clears the member. That is different from a launch, where an empty object is sent as `""`.

| `op` | Required | Effect |
|------|----------|--------|
| `add_member` | `member_id`, `node_name` | Optional `nickname`, `position`, `width`, `height`, `parameters`. |
| `remove_member` | `member_id` | Drop the member and every cable that touches it. |
| `connect` | both ends and `kind` | One cable. See below. |
| `disconnect` | both ends | `kind` optional. A missing cable still replies `ok`. |
| `set_parameters` | `member_id`, `parameters` | Replace that member's parameters. |
| `place` | `member_id`, `position` | Move the member. Optional `width` and `height`; omit a size to leave it. |
| `save` | nothing else | Re-read every model's parameters and write the file. |

`place` is not in the original op list. The graph file already stores `position`, `width`, and `height`, and a drag cannot be saved without a command that carries them. Resize is not its own op; it is `place` with a size.

Each command is applied to the live graph and then written to the graph file with the same temp-file replace the canvas uses. `save` does that write from the models' `read_parameters` rather than from the command (the command carries no values). If the write fails, the runner rolls the live change back and replies `save_failed`.

`connect` rules, after seating:

- The same source and the same input again replies `ok` with `result` `{"status": "present"}` and does not add a second cable.
- A different source on an input that already has a cable replies `input_taken`. One input, one cable. One output may feed many inputs.
- A kind that is not both pins' kind replies `kind_mismatch`.
- Otherwise the cable is added and `result` is `{"status": "added"}`.

`kind` is stored as the live kind: `where` becomes `task`, `whatwhy` becomes `work_order`, `gh` becomes `repo`, `wildcard` becomes `when`. Pin names on the command are not rewritten. The runner seats them the way the canvas seats a saved end: the model's exact pin name wins, otherwise the seat map (`why` / `whatwhy` → `work_order`, `where` → `task`, `wildcard` / `poll` → `when`, `git` / `gh` → `repo`). A name the model does not declare is `unknown_pin`.

The file objects are the ones the canvas writes. A member is `member_id`, `type` `samdesk`, `nickname`, `node_name`, `position`, `parameters`, `data` (`node_name`, and `width` / `height` when known). A connection is `src` / `dst` (`member_id`, `name`, `role`) and `kind`. A blank nickname is stored as the node name. Loading a graph does not by itself rewrite the file; the next design command or `save` writes seated pin names and canonical kinds, which is what the canvas already does when it saves.

`member_record`, `connection_record`, `seat_connection`, `classify_connect`, and `without_member` build those objects. They are not a second graph loader. `GraphModel` remains the loader.

## Heartbeat

`RUNNER:HB:<graph>` fields: `v`, `graph`, `pid`, `status`, `beat_at`.

The runner refreshes it every 5 seconds and sets the TTL to 15 seconds. `status` is `starting`, `running`, `reloading`, or `stopping`. `pid` is required except while `starting`. The Supervisor treats the runner as dead when the key has been missing for 20 seconds. On `stop` the Supervisor deletes the key after the process is gone.

The numbers match `NODEHB` today. They are their own constants. A change to the node heartbeat does not change this protocol.

## Errors

`RUNNER:ERROR:<graph>` fields: `v`, `graph`, `code`, `detail`, `at`, `member_id`, `correlation_id`. The runner and the Supervisor both write it. `detail` is one line, cut at 500 characters.

Codes this version names: `bad_message`, `unknown_op`, `not_running`, `unknown_graph`, `unknown_member`, `unknown_node`, `unknown_pin`, `unknown_action`, `bad_args`, `action_failed`, `action_result`, `parameters_differ`, `kind_mismatch`, `input_taken`, `correlation_conflict`, `backend_failed`, `save_failed`, `reload_failed`, `model_error`, `timeout`, `not_json`.

A parser accepts any other token of the same shape, so a later writer can add `runner_lost` without a version bump. It rejects a sentence.

When Redis itself is down, log `Redis down` at ERROR on `samdesk.runner` and on `samdesk.supervisor`. Do not invent a side channel. The error stream cannot be written if Redis is down. The canvas and the Supervisor show that condition; they do not pretend the last snapshot is live.

## Headless bus

Inside one runner, a cable is one of four classes. `bus_class` maps a legacy spelling forward. `kinds_compatible` does not: both ends must already be the same live kind, which is what `samdesk_ui.cables.kinds_compatible` does. The live list is `PIN_KINDS`, and the UI module imports that tuple rather than keeping a second one.

| Live kind | Class | Delivery |
|-----------|--------|----------|
| `signal`, `color`, `gate`, `model`, `repo`, `target`, `command`, `folder` | value | Latest value. `on_value` / `emit_value`. A gate is a finite number, not a WHEN. Color is three finite numbers. The string kinds are strings. `folder` is a grant name (`is_folder_name`) or empty, never a path. |
| `when` | when | `on_when` / `emit_when`. No value. |
| `work`, `why`, `work_order`, `task` | address | `on_address` / `emit_address` with a flat WORK-shaped map. The bus still calls `dispatch_work`. |
| `json` | json | One packet, `event` and `delivery` non-empty, `body` an object. `on_json` / `emit_json`. This is not `json_cable.packet()`, which builds a pull-request packet only. |

Legacy spellings a loader already rewrites, and this protocol rewrites the same way: `wildcard` and `poll` → `when`, `git` and `gh` → `repo`, `whatwhy` → `work_order`, `where` → `task`. `why` stays a kind.

These Redis keys are unchanged. The runner uses them; it does not redefine them.

| Key | Type | Role |
|-----|------|------|
| `WORK:` | hash | Order body. An addressing cable still `HSET`s `WORK:<order_id>`. |
| `WORK:` | pub/sub | The wake-up, `PUBLISH` `WORK:<input_id>`. Commands and events are streams. This pub/sub stays, because the wire contract stays. |
| `CLOUDFINISHED` | stream | Factory failure and cancel. |
| `CLOUDRUN:` | hash | Live cloud-agent run. |
| `CLOUDSETTLED:` | hash | Settled cloud run. |
| `CLOUDSETTLED_SEQ` | string | Settled-run sequence. |
| `REMOTERUN:` | hash | Live remote-agent run. |
| `CLOUDMACHINES` | hash | Connected personal machines. |
| `CLOUDTARGET:` | hash | Selected machine for one member. |
| `CLOUDQUEUE:` | list | Orders waiting on one member. |

`UNCHANGED_WIRE` is that table, built from the wire modules so a copied string cannot drift.

A model that wants a periodic call sets `wants_tick`. The runner calls `tick(dt)` at about 10 Hz (`TICK_HZ`). Other models are not ticked. This is not the canvas frame tick.

## Node model

`NodeModel` in `samdesk_contracts.runner.model` is the base a headless node subclasses. The module docstring is the contract for how a model declares pins, parameters, and back-ends, and how a view binds to the snapshot instead of to the object. The base is concrete: `tick`, `on_value`, `on_when`, `on_address`, and `on_json` do nothing unless overridden, so a model that only answers an action does not stub the rest. It stays in contracts because it imports neither Dear PyGui nor a node.

`ModelSpec` is what `get_model_spec` will return. Discovery of that function is a later wave. This package does not call it.

## Who may write, later

Not installed. Not enforced. Listed so a later ACL can name the keys without a protocol change.

| Key | Writer | Readers |
|-----|--------|---------|
| `RUNNER:LIFECYCLE` | canvas | Supervisor |
| `RUNNER:CONTROL:<graph>` | Supervisor | that runner |
| `RUNNER:DESIGN:<graph>` | canvas | that runner |
| `RUNNER:ACTION:<graph>` | an operator of a graph a person has started | that runner |
| `RUNNER:BACKEND` | runners | Supervisor |
| `RUNNER:REPLY:<correlation_id>` | the consumer of the request | the caller |
| `RUNNER:STATE:*`, `RUNNER:EVENT:<graph>`, `RUNNER:HB:<graph>` | that runner, and the Supervisor for `stopped` / deleting the heartbeat | canvas, Supervisor |
| `RUNNER:ERROR:<graph>` | that runner and the Supervisor | canvas, Supervisor |

Orchestrators operate graphs a human has started. They write `RUNNER:ACTION:<graph>`. They do not write lifecycle or design. This project does not check that.
