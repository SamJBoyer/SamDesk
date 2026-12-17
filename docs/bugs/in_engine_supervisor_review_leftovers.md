Status (2026-11-14): all five items resolved on dev. Tests: `tests/test_supervisor_resilience.py`. A follow-up found in that pass is also fixed: `docker compose down` killed the canvas before the Engine logged `Supervisor stopping`, because tini signals only `docker/entrypoint.py` and that script died on SIGTERM. The entrypoint now passes SIGTERM to the canvas and waits (25 s, compose `stop_grace_period` 30 s); the Engine turns SIGTERM into `request_stop()` and shuts down from the frame loop. Tests: `tests/test_engine_sigterm.py`.

# In-Engine Supervisor: review leftovers

Found 2026-11-14 while reviewing 2e2ef2c..5de98b7 (Supervisor folded into the
Engine). The one clear bug from that review, a launch slipping past the final
`kill_all`, is fixed in 999e3bf. The items below were not fixed, because each
one needs a design call or the risk is small. Paths are under
`source/engine/samdesk_engine/supervisor/` unless noted.

## 1. Lock expiry without a rival kills every BE, with no recovery (medium)

`_heartbeat_loop` (`stream_server.py`) treats any failed `refresh_lock` as
"another Engine holds it". `_REFRESH` also returns 0 when the lock simply
expired, which happens if Redis was unreachable for more than 10 s (the
exception branch only logs) or if the process was suspended (laptop sleep, a
debugger breakpoint). The Supervisor then kills all its BEs, goes to `lost`,
and logs "another Engine holds it" even when no other Engine exists.
`SUPERVISOR:ALIVE` is gone, so the board skips every launch until someone
presses "start be". A possible fix: when the lock is free, re-acquire it with
`acquire_lock` and keep running, and declare `lost` only when another token
holds it.

Status: resolved. `redis_bus.heartbeat_lock` is one Lua call: extend while
ours, take an absent lock back with the same token (ALIVE rewritten too), or
return the other token. `_heartbeat_loop` logs a warning on a take-back and
keeps the back-ends; it declares `lost` only on another token. Redis errors are
logged once and retried every 2.5 s. Cleanup still runs only in `start()`.

## 2. "Send" can run `Supervisor.start()` on the frame thread (low-medium)

`SupervisorPanel._on_send` calls `_ensure_backend()` synchronously
(`source/canvas/samdesk_canvas/panels/supervisor.py`). When ALIVE is missing,
that runs `Engine.ensure_supervisor()`, and so `Supervisor.start()`, inside a
button callback on the frame thread. That means a Redis connect, a SCAN of
`RUNNINGNODES:*` / `NODEHB:*`, and backend discovery. After a lock loss it
also means `_teardown`: three thread joins of up to 3 s each, plus
`kill_all` grace. This is better than the old 12 s spawn wait, but it still
blocks a frame. "start be" already uses `offload`. "Send" should use it too.

Status: resolved. "send" and "start be" share `_ensure_backend_async`: the
`backend_ok` check, `Engine.ensure_supervisor`, the send's `LAUNCHREQUEST`, and
the status refresh (with its node-tree rescan) all run on the offload worker;
`on_done` logs the result on the frame thread.

## 3. "start be" racing Engine shutdown restarts the Supervisor (low)

`_start_backend_async` runs `Engine.ensure_supervisor` on an offload worker.
If shutdown's `stop_services()` runs first, the worker's `Supervisor.start()`
takes the lock again after the stop. No BE launches, because the board is
gone. The lock is never released, so the next Engine on another host waits
out the 10 s TTL. On the same host it is taken over at once, because the pid
is dead. A fix is a `closed` flag that `stop_services` sets and
`ensure_supervisor` checks.

Status: resolved. `stop_services` sets `Engine._closing` and bumps a
generation under `_services_lock`. `ensure_supervisor` refuses while closing,
and a start that finishes after a stop stops that Supervisor (releasing the
lock) and returns False. `start_services` clears the flag.

## 4. `stop_services` sits last in `Engine.shutdown`'s `finally`; no atexit (low)

If `bind_pubsub(None)`, `pubsub.reset()`, or `frame_pump.reset()` raises in
that `finally`, `stop_services()` is skipped and the BEs outlive the Engine.
Nothing else stops them: there is no `atexit` hook, and on Windows children
do not die with the parent. In practice those calls do not raise.
`main.py` also runs `start_services()`, then `load_boot_graph()`, and only
then `run()`. An exception between them leaves the lock to its TTL, but by
then no BE has been launched yet.

Status: resolved. `Engine.shutdown` calls `stop_services()` in an inner
`finally`. `start_services` registers an `atexit` hook that calls
`stop_services()`; `stop_services` unregisters it. Both are idempotent.

## 5. Windows tree kill skips grandchildren when the BE exits during grace (low, pre-existing)

`ProcessRegistry._shutdown_one` sends `taskkill /T` and then waits. It sends
`taskkill /F /T` only while the BE's own pid is still alive. If the BE exits
during the grace period and leaves children of its own, those children are
never killed. `kill_pid_tree` has the same pattern. This is related to item 2
of `supervisor_singleton_and_shutdown_robustness.md` (POSIX process group).

Status: resolved. Windows: `launch_spec` starts each BE with
`CREATE_SUSPENDED`, assigns it to its own Job Object with
`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (`supervisor/winproc.py`, ctypes), then
resumes it. `_shutdown_one` ends with `TerminateJobObject`, so the force step
reaches the tree even when the BE has already exited. The reaper closes the job
of a BE that exited on its own. `kill_pid_tree` (an earlier Engine's orphans)
snapshots the tree and holds a handle to each member before the grace period,
then terminates the ones still running. POSIX: BEs start with
`start_new_session=True` and SIGTERM / SIGKILL go to the process group. This
also resolves item 2 of `supervisor_singleton_and_shutdown_robustness.md`.
