# Dispatch path lock-in fixes

## Issue

Nine verified defects in the dispatch path (TicketDispatcher / MergeResolver / TestDispatcher -> WorkStage -> Switch -> CursorCloudFactory / CursorRemoteFactory) could lose an order, launch one twice, or leave a paid VM running. They were fixed before the structural refactor so the current working state is locked in.

## Change

Behavior changes, each with a regression test (`tests/test_dispatch_lockin.py` unless noted):

- **`WorkUndelivered`** (`samdesk_contracts.wire.work`, a subclass of `WorkUnrouted`): `dispatch_work` raises it when `PUBLISH` reaches 0 receivers. It carries `order_id`, `sink_id`, `delivered`. The orphan `WORK:<order_id>` hash is **kept** (the only record of the loss; a hash never starts work). `dispatch_to_connected_sinks` tries every sink, then raises one aggregate. Callers that already catch `WorkUnrouted` still work; TicketDispatcher, MergeResolver and TestDispatcher now say "Not delivered #N" and claim only the orders that did land. Any test or script that dispatches to a sink with no subscriber must subscribe first or catch `WorkUndelivered`.
- **WorkStage and Switch listeners** reconnect with backoff (0.5 s doubling to 8 s) until shutdown, guard each message, and report failures through `log_fe_error` and the face (WorkStage: red ticket row and tooltip; Switch: red tap button and tooltip). A forward with no WHERE sink, or into a factory nobody listens on, is shown the same way. The ticket-row tooltip on WorkStage now shows the fault while one exists, so a WorkStage with no reachable Redis no longer shows its plain tip (`tests/test_work_stage_face.py` updated).
- **TicketDispatcher session claims expire** after `SESSION_CLAIM_TTL_SEC` (15 min) if no run, queue entry, or settled row appears.
- **CursorRemoteFactory recovers `CLOUDQUEUE:<sink_id>` only.** It no longer re-queues every `WORK` hash for its id. An order sent while the node was not running is refused at its sender, not recovered later. Two restart tests in `tests/test_cloudremote_flow.py` now subscribe before placing orders.
- **A failed `cancel` is retried.** The run hash is kept with `cancel_pending` (plus `settle`, `settle_url` for what to do once it lands) and `poll_runs` retries only the cancel, without a second `CLOUDFINISHED`, `CLOUDSETTLED` write, or issue link. Covers the first-PR handoff, a failed run, and a finished fix.
- **`fixes_pr`** (`FIXES_PR_FIELD`): optional WORK field, set by TestDispatcher and MergeResolver. The cloud manager treats the order as a fix on that pull whatever `ref` is called (no second pull, no `Closes #N`); absent, it falls back to the old ref rule. It rides through WorkStage `assemble_package` and Switch `payloads_for` unchanged and is copied onto the `CLOUDRUN` hash.
- **SDK timeouts** in `CloudFactoryManager/runtime.py`: `SDK_CALL_TIMEOUT_SEC` (120 s) per call, a wider backstop for a whole launch. A timeout is `AgentStartupError` while launching, `AgentRunError` (`SdkCallTimeout`) otherwise. `_ensure_client` is guarded by an `asyncio.Lock`, so a restart starts one bridge.
- **TestDispatcher in-flight guard** keyed by (pull, skill): the session set (15 min, `INFLIGHT_TTL_SEC`) plus, when Redis is readable, a live `CLOUDRUN` / `REMOTERUN` or `CLOUDQUEUE` order. The row stays off the board while one is in hand; a finished run or another skill releases it.
- **Poll loops** in TicketDispatcher, TestDispatcher and MergeResolver catch any error from a fetch, show "Poll failed: ..." and `log_fe_error`, and keep running. **Shutdown** closes the Redis client of those three nodes plus WorkStage and Switch (and the pubsub).

Also: `tests/test_ticket_dispatcher_sequence.py` forces an unreachable Redis in the "refuses to guess" test, and its `_open_context` tests and the two `dpg_context` tests in `tests/test_test_dispatcher.py` carry the `canvas` marker. Contracts are documented in `source/contracts/redis/README.md` (new "WORK delivery" section); the five touched node READMEs describe the new behavior.

## Notes

- Not done, on purpose: MergeResolver's memory-only fixing state, the send-failure untracked agent, Remote `poll_once` machine listing, Remote `CLOUDTARGET` duplicates, `CableGraph.addressed_sinks` from worker threads (deferred bug notes).
- `FakeCloudFactory` / `CursorCloudFactory` tests that patch `runtime._run` with a one-argument lambda still work: the timeout lives inside `_run`, and launch maps it to `AgentStartupError`.
- Verified on a throwaway Redis: `-m "not canvas"` passes; the canvas tests of the touched files pass. Failures that remain on the canvas run exist on a clean `HEAD` too: `test_node_layout` for MergeResolver / TestDispatcher / TicketDispatcher (status row zoom), `test_cloud_factory_scale`, `test_canvas_harness::test_delete_key...`, `test_modules::test_make_module...`, and the Windows-only selection tests.
