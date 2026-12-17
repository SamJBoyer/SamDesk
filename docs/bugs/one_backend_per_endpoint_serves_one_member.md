Status (2026-11-13): fixed on dev (commit 66219e2) with the BE-per-member model. The Supervisor treats `(node_endpoint, MEMBER_ID)` as the singleton key; the canvas launches, keeps across a graph switch, and kills by that key (`BackendKey` in `display_engine.py`). Two members of one type run two processes; deleting one kills only its BE; a re-added node gets a fresh BE inside the kill window. A BE with no `MEMBER_ID` goes only when its endpoint leaves the board. BE-per-type was rejected because CursorRemoteFactory's manager keeps per-input state (selection, queue, one agent per machine). Tests: `tests/test_graph_switch_backends.py`, `tests/test_backend_singleton.py`, `tests/test_graph_bar.py`.

# One backend per endpoint is launched with only the first member's id

Found 2026-11-13 in a read-only sweep. Deferred: the fix is the BE-to-member
model (one BE per node type, or one BE per member), which is a refactor
decision.

## What goes wrong

A BE is one process per `FeSpec.backends` endpoint, but a factory BE serves
exactly one WORK input, and the input is the member id it was started with.

- `DisplayEngine._maybe_launch_backend` sets
  `parameters["MEMBER_ID"] = member.member_id`
  (`source/canvas/engine/display_engine.py:387`) and then skips the launch when
  the endpoint is already in `client.list_running()` and not in
  `force_relaunch` (`~543-545`, "BE ... already alive; skip LAUNCHREQUEST").
  `host_all_members` also keeps a per-pass `launched` set so a second member
  of the same endpoint in one graph load is skipped (`537-541`, set by
  `host_all_members` at `558`).
- The consumer reads that one id. `CloudFactoryManager` takes `input_id` from
  `MEMBER_ID` (`source/nodes/CursorCloudFactory/CloudFactoryManager/manager.py:903-909`),
  opens one `FieldInbox` on `WORK:<input_id>` (`manager.py:132-136`), and
  `_ingest` / `poll_orders` only drain that channel (`149-183`).
  `CursorRemoteFactory`'s manager subclasses it, so it has the same limit, and
  it reads `CLOUDTARGET:<input_id>` for that one id
  (`source/nodes/CursorRemoteFactory/CloudRemoteManager/manager.py:61-66`).

## Trigger

1. **Second member of the same type.** Put two CursorCloudFactory nodes on a
   board (or two CursorRemoteFactory nodes) and cable a WorkStage to each. The
   first BE starts with member A. Member B's launch is skipped. Orders for B
   are PUBLISHed on `WORK:<B>`, which no process subscribed to, so they sit as
   WORK hashes forever and B's front-end shows them queued. For the Remote
   node the dropdown writes `CLOUDTARGET:<B>`, which nothing reads either.
2. **Delete the first of two.** `delete_selected` kills only
   `outgoing - staying` endpoints (`display_engine.py:258-267`). Deleting A
   while B remains leaves the endpoint in `staying`, so nothing is killed. The
   BE keeps serving the deleted member's id, and B is still unserved.
3. **Delete and re-add inside the async kill window.** Delete the only member
   (KILLREQUEST is fire-and-forget; the old BE stays in `list_running` until
   it exits), then drop a new one from the catalog. A catalog drop passes no
   `force_relaunch` (`on_graph_drop`, `display_engine.py:308-331`;
   `_maybe_launch_backend` docstring), so the launch is skipped because the BE
   "is already alive". The old BE then exits and there is none. Even if it
   survived, the re-added node has a new member id (`uuid4()` in
   `source/canvas/engine/samdesk_member.py:100`), so the old BE would serve
   the wrong input. The graph-switch path handles the same race with
   `force_relaunch` (`display_engine.py:764`;
   `tests/test_graph_switch_backends.py` covers it), but the catalog-drop path
   does not.

## Evidence

The code above. The existing tests cover single-member boards and graph
switches (`tests/test_graph_switch_backends.py`: kill scoped to outgoing
endpoints, relaunch when the member id differs). None drops a second member of
the same type or re-adds inside the kill window.

## Impact

A silently dead second factory node: the board looks wired, orders queue, and
no agent launches. A re-added factory after a delete can leave the board with
no BE at all until the user presses "start be" in the Supervisor panel or
reloads the graph.

## Direction for the refactor

Decide the model first, then make the launch path follow it:

- **BE per member:** `launch_node(endpoint, parameters)` already carries
  `MEMBER_ID`. Key "already running" on `(endpoint, MEMBER_ID)` instead of
  endpoint, and kill by member on delete. Costs one process per node.
- **BE per type, many inputs:** the manager subscribes to a set of input ids
  that the canvas updates (an `INPUTS:<endpoint>` set in Redis, or the BE
  discovers its inputs from the `WORK` hashes' `graphtype`), and `MEMBER_ID`
  is dropped from the launch packet.
- Either way, make delete+add idempotent: track pending kills in the engine
  and force the launch when the endpoint (or member) has a KILLREQUEST in
  flight, as the graph-switch path already does.
- Add tests for: two members of one type, delete-one-of-two, and delete then
  re-add before the first KILLREQUEST is consumed.
