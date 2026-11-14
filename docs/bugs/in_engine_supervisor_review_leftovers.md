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

## 2. "Send" can run `Supervisor.start()` on the frame thread (low-medium)

`SupervisorPanel._on_send` calls `_ensure_backend()` synchronously
(`source/canvas/samdesk_canvas/panels/supervisor.py`). When ALIVE is missing,
that runs `Engine.ensure_supervisor()`, and so `Supervisor.start()`, inside a
button callback on the frame thread. That means a Redis connect, a SCAN of
`RUNNINGNODES:*` / `NODEHB:*`, and backend discovery. After a lock loss it
also means `_teardown`: three thread joins of up to 3 s each, plus
`kill_all` grace. This is better than the old 12 s spawn wait, but it still
blocks a frame. "start be" already uses `offload`. "Send" should use it too.

## 3. "start be" racing Engine shutdown restarts the Supervisor (low)

`_start_backend_async` runs `Engine.ensure_supervisor` on an offload worker.
If shutdown's `stop_services()` runs first, the worker's `Supervisor.start()`
takes the lock again after the stop. No BE launches, because the board is
gone. The lock is never released, so the next Engine on another host waits
out the 10 s TTL. On the same host it is taken over at once, because the pid
is dead. A fix is a `closed` flag that `stop_services` sets and
`ensure_supervisor` checks.

## 4. `stop_services` sits last in `Engine.shutdown`'s `finally`; no atexit (low)

If `bind_pubsub(None)`, `pubsub.reset()`, or `frame_pump.reset()` raises in
that `finally`, `stop_services()` is skipped and the BEs outlive the Engine.
Nothing else stops them: there is no `atexit` hook, and on Windows children
do not die with the parent. In practice those calls do not raise.
`main.py` also runs `start_services()`, then `load_boot_graph()`, and only
then `run()`. An exception between them leaves the lock to its TTL, but by
then no BE has been launched yet.

## 5. Windows tree kill skips grandchildren when the BE exits during grace (low, pre-existing)

`ProcessRegistry._shutdown_one` sends `taskkill /T` and then waits. It sends
`taskkill /F /T` only while the BE's own pid is still alive. If the BE exits
during the grace period and leaves children of its own, those children are
never killed. `kill_pid_tree` has the same pattern. This is related to item 2
of `supervisor_singleton_and_shutdown_robustness.md` (POSIX process group).
