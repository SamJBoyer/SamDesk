# Runners W1: runtime core (headless bus, model host, scheduler)

## Issue

#495, wave 1 of the graph runners project (#492). Build what a graph runner runs node models on, with no display, on the W0 contract (`source/contracts/redis/runner.md`, `samdesk_contracts.runner`). No node is migrated and no runner process exists yet (waves 3 and 2).

## Change

New core package `source/runtime/samdesk_runtime` (`pyproject.toml` beside it, like `ui/`). It imports `samdesk_contracts` and the standard library only.

- `scheduler.Scheduler`: one single-thread event loop (not asyncio: it never fires a timer early, and tests drive it with `run_once`). `call_soon` (alias `call_soon_threadsafe`), `call_at`, `call_later` → `Handle.cancel()`; `call_every(interval, fn(dt))` → `Repeating` (fixed rate, real `dt`, skips rather than bursts after a stall; this is the logic tick); `submit(fn, on_done, on_error)` (4 workers, callbacks on the loop, failures without `on_error` go to `exception_handler`); `redis()` (the loop's command client from `redis_factory`); `subscribe(channel, on_message, transform=, on_error=)`; `run` / `run_once` / `run_for` / `run_until(pred, timeout)` / `stop` (any thread) / `close`. A raising callback is logged via `exception_handler(exc, where)` and the loop keeps going.
- `subscriptions.RedisSubscriber` / `Subscription`: one thread owns the pub/sub connection (redis-py's `PubSub` is not thread-safe); subscribe changes are queued to it. `transform(client, data)` runs on that thread in message order, then `on_message` on the loop. Reconnects with backoff and resubscribes; `Subscription.ready` / `wait_ready()` (Redis confirmed it, so `PUBLISH` counts it); `on_fault(text)` on the loop.
- `bus.HeadlessBus` / `MemberPort` / `Cable`: the cable table and the `ModelPort` each model gets. Rules and delivery as in runner.md "Cables on the headless bus": kinds from `runner.kinds` (`kinds_compatible`, `canonical_kind`, `bus_class`), one cable per non-addressing input (replace), addressing pair once, value / packet / WHEN / address semantics, re-entry guard, synchronous in-order delivery. `connect` / `disconnect` take graph-file connection records. A member added with `pins=None` (no model, or a broken one) still holds cables, trusting the record's kind, so back-end-only nodes stay addressable. Hooks `on_output`, `on_when`, `on_changed`, `on_error`. A port call off the loop thread raises `RuntimeError`. `MemberPort.close()` cancels the member's timers and drops its late worker callbacks.
- `host.ModelHost` / `Member`: `add_member(member_id, node_name, model_cls|None, parameters=, state=, start=)` (runs `check_model_class`; `no_model` / `error` statuses), `connect`, `disconnect`, `start`, `start_member` (`start()`, tick when `tick_hz > 0`, `WORK:<member_id>` subscription when `address_sink`, hash loaded on the subscriber thread by `load_work_message`), `stop_member`, `stop`, `remove_member`, `reload_member(member_id, new_cls)` (state → stop → build → restore → start → replay value inputs; cables to pins the new class dropped are cut and returned), `call(member_id, action, args)`, `set_parameters`, `snapshot(member_id)` (node_name, status, state, outputs, parameters, error). Hooks `on_changed`, `on_output`, `on_when`, `on_error(member_id, code, detail)`.
- `errors.RunnerError(code, detail)`: code is a `protocol.ERROR_CODES` value, so wave 2 replies `reply_error(id, exc.code, exc.detail)`.

Shared code instead of copies: `samdesk_contracts.wire.work.dispatch_to_inputs(redis, inputs, contract, *, output_id, graph, pin)` is the old body of `samdesk_ui.cables.dispatch_to_connected_inputs`, which now calls it; the headless bus calls it too. Wire format unchanged.

Import path: `"runtime"` is in `samdesk_contracts.paths.CORE_PACKAGE_DIRS` (after `contracts`), so `apply_import_path`, the container, and back-ends see it; `tests/conftest.py` and `tests/node_harness.py` put `source/runtime` on `sys.path`. `tests/test_package_boundaries.py`: runtime may not import `dearpygui`, `samdesk_ui`, `samdesk_engine`, `samdesk_canvas`; contracts and ui may not import `samdesk_runtime`; a subprocess imports every runtime module with only contracts and runtime on `PYTHONPATH`.

Docs: runner.md status line, the address row (shared helper), and value semantics clarified (no call on a new cable when the output has no value; replacing a cable is not a cut; `None` write clears; values stored as JSON reads them back). No contract defect needed fixing.

## Decisions a later wave should know

- `MemberPort.dispatch` does HSET + PUBLISH synchronously on the loop thread, because `ModelPort.dispatch` returns order ids. Local Redis makes that about a millisecond.
- `set_parameters` on a `no_model` / `error` member is `not_running` (nothing to check names against). Wave 2 may want to keep raw parameters for a back-end-only member; `Member.parameters()` returns the ones it was added with.
- Legacy pin names (`git`, `gh`, `wildcard`, …) are not rewritten by the bus; a declared member refuses an undeclared pin name with `conflict`. The graph loader (wave 2) must seat names as `graph_model` / the display engine do.
- Mux parked pins (`live=False`) are not modelled: `PinSpec` has no `live`. Issue Selector's migration (wave 3) has to add that.
- Snapshot coalescing (100 ms, `MEMBER_PUBLISH_MIN_SEC`) is wave 2's: the host only calls `on_changed`. `snapshot()` reports a raising `state()` without calling `on_changed`, so a publisher calling it from that hook cannot loop.
- Hook exceptions after build are reported (`failed`) and kept in `Member.error`; the member stays `ok`. Build or restore failures make it `error`.

## Tests

`tests/test_runtime.py` (36 tests, headless; `tests/fake_redis.py` is a small in-memory Redis, the repo has no fakeredis): scheduler order, timers never early and within 80 ms, cancel, cross-thread calls, submit callbacks on the loop, error handler, `call_every` dt and no burst, subscriber transform and reconnect; value, packet, WHEN propagation, values before WHEN, re-entry, legacy kind, refusals, replace, JSON-ready; addressing through the WORK contract (fields, cabled once, `WorkUnrouted`, partial `WorkUndelivered`), `address_sink` delivery on the loop; tick only for opted-in models; member timers and workers die with it; actions and inputs with every error code; parameters; state JSON round trip into a new host; reload; error members; one real-Redis WORK round trip (`redis` mark).

Windows host, repo `.venv`, throwaway Redis on 6393: `pytest tests/test_runtime.py tests/test_package_boundaries.py tests/test_runner_contract.py tests/test_canvas_root.py tests/test_discovery.py` 108 passed. `pytest -m "not canvas" --ignore=tests/test_task_stage_face.py` (that file needs Pillow, missing in this venv) 1182 passed, 1 failed (`test_wire_contract::test_prompt_payload_inlines_picture_bytes`: `cursor_sdk` not installed, as in W0), 8 skipped. Because `samdesk_ui.cables.dispatch_to_connected_inputs` now calls the shared helper, the canvas files `test_dispatch_lockin`, `test_cables`, `test_composed_chains`, `test_cable_mux` were run too: 66 passed.
