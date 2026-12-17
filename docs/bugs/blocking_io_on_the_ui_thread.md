Status (2026-11-14): the remaining item is fixed. The Supervisor runs inside the Engine (`samdesk_engine.supervisor`), and `Engine.start_services()` no longer waits for a child process: `Supervisor.start()` takes the lock and starts threads. The panel's "start be" calls `Engine.ensure_supervisor()` on an `offload` worker. No hanging-Redis test was added.

Status (2026-11-13): mostly fixed on dev (commit 75dc2fa). New `samdesk_contracts.offload` runs work on a pool and delivers results on the frame thread (drained by `frame_pump.tick`). The Supervisor panel's timed status poll and "start be" run there; an explicit refresh stays synchronous. The log tail reads only the last 64 KiB. `xdpyinfo` runs on a worker. `redis_connect` now defaults `socket_connect_timeout=2`, `socket_timeout=5`, and `health_check_interval=30` (pass `socket_timeout=None` to opt out), which covers the node heartbeat client. Still open: `Engine.start_services()` still waits for `ensure_supervisor_running` before the first frame, and no hanging-Redis test was added. The panel now lives at `source/canvas/samdesk_canvas/panels/supervisor.py`.

# Blocking I/O on the UI thread: Redis polls, log reads, supervisor start, xdpyinfo

Found 2026-11-13 in a read-only sweep. Deferred: the fix is "no I/O on the
frame thread", which is an engine-level rule, not four local patches.

## What goes wrong

`Engine.step` runs every panel's `on_frame` on the single frame thread. Four
things on that path do synchronous I/O with no timeout or no bound:

1. **Supervisor panel Redis poll, once a second.**
   `SupervisorPanel._on_frame` calls `_poll_status`
   (`source/canvas/supervisor/panel.py:266-287`, `_STATUS_POLL_S = 1.0`). It
   runs `client.redis_ok()` (a `PING`), `backend_ok()` (`EXISTS`), and
   `list_running()` (`SCAN` plus one `HGETALL` per heartbeat key,
   `source/contracts/samdesk_contracts/supervisor_client.py:226-240`). The
   client comes from `redis_connect`, which is `Redis.from_url(url, ...)` with
   only the caller's kwargs (`supervisor_client.py:129-137`), and
   `SupervisorClient.__init__` passes none (`175-178`). No `socket_timeout`
   and no `socket_connect_timeout`, so a Redis that accepts the connection and
   then stops answering (container paused, Docker VM stalled) blocks the frame
   thread until the OS gives up.
2. **Log tail re-reads the whole file.**
   `_poll_status` ends in `_refresh_lists` -> `_refresh_process_log` ->
   `_tail_file`, which does `Path.read_text()` on the entire log and then keeps
   the last 200 lines (`panel.py:169-181`, `_PROCESS_LOG_TAIL = 200`). Session
   logs are never rotated, so the cost grows with uptime, once a second, on the
   frame thread.
3. **"start be" blocks for up to 12 seconds.** The button callback calls
   `ensure_supervisor_running(timeout=12.0)` (`panel.py:289-294`, `340-342`;
   `supervisor_client.py:306-394`), which spawns the process and then polls
   `backend_ok()` with `time.sleep(0.25)` until the deadline. DPG callbacks do
   not run on the frame thread today (see
   [dpg_callbacks_race_the_frame_thread.md](dpg_callbacks_race_the_frame_thread.md)),
   but once that is fixed this lands on the frame thread. Engine boot also
   calls it (`source/engine/samdesk_engine/services.py:34`), so a slow
   Supervisor start delays the first frame by the same amount.
4. **`xdpyinfo` every 0.5 s.** `Engine._follow_display` runs on each frame
   when `fill_display` is on and, every `_DISPLAY_POLL_S = 0.5`, calls
   `display.read_display_size()`
   (`source/engine/samdesk_engine/engine.py:66`, `580-592`;
   `source/engine/samdesk_engine/display.py:34-51`). That is
   `subprocess.run(["xdpyinfo"], timeout=2)`: a fork/exec plus an X round trip
   on the frame thread, twice a second, with a 2 s ceiling.

The same missing timeout is everywhere `redis_connect` is called. Of the 13
`redis_connect(` call sites, the ones that set anything set only
`socket_connect_timeout` (WorkStage, Switch, MergeResolver, TestDispatcher,
TicketDispatcher, the supervisor's own `connect_handles`). Only
`samdesk_contracts/trace.py:100` and the CloudFactory front-end
(`cloud_factory_frontend/app.py:252-253`) set `socket_timeout`. The node
heartbeat client (`source/contracts/samdesk_contracts/node_runtime.py:185`)
sets neither, and its heartbeat thread does `expire`/`hset` on it
(`247-256`). A hung Redis stalls that thread, `NODEHB:<uid>` expires after its
TTL, and the node looks dead to `list_running` while it is still running.
The canvas-side graph code (`display_engine.py` `_maybe_launch_backend`,
`_kill_running_backends`) builds a fresh `SupervisorClient()` per call on the
same terms.

## Trigger

- Run the canvas on the host against the compose Redis
  (`redis://127.0.0.1:6379/0`) and stall Docker (pause the VM, or a Redis that
  accepts and never replies): the frame thread blocks in `_poll_status`, the
  viewport stops repainting, and the FPS monitor reports a dropped-frame
  alert. Inside the container Redis is local, so a hang there is unlikely; the
  risk is the host and remote setups.
- Leave the canvas open for a day: the supervisor log grows, and every second
  the whole file is read and split.
- Any run in the container with `fill_display` on: the 0.5 s `xdpyinfo` spawn
  is a steady source of frame-time spikes. That is the likeliest origin of the
  `alert: dropped N frames` lines in `output/perf/fps.log`
  (`source/engine/samdesk_engine/fps.py`, `_alert_text`) on an otherwise idle
  canvas. Not measured;
  worth profiling before and after.
- On Windows, a `REDIS_URL` with `localhost` pays about two seconds per new
  client waiting on `::1` (see `_maybe_warn_localhost_redis`,
  `supervisor_client.py:43-61`).

## Impact

Frame hitches and dropped-frame alerts in the container, a frozen window if
Redis stalls, a growing per-second cost from the log tail, and nodes that
falsely vanish from the running list when their heartbeat thread hangs.

## Direction for the refactor

- One rule: nothing on the frame thread blocks. Move the supervisor panel's
  status poll, log tail, and "start be" to a worker that posts results through
  the `pubsub` bus or a queue the panel drains in `on_frame`.
- `redis_connect` sets a default `socket_connect_timeout` and `socket_timeout`
  (a couple of seconds) and `health_check_interval`, with an opt-out for
  blocking readers such as `FieldInbox`.
- Tail logs with a seek from the end (read the last ~64 KiB), or keep a
  per-file offset; consider rotating the session log.
- Read the display size from the X connection that already exists (RandR
  event or `dpg.get_viewport_*`), or poll `xdpyinfo` on a worker thread.
- Add a fake-Redis-that-hangs test (a socket that accepts and never replies)
  and assert `step()` still returns in a frame.
