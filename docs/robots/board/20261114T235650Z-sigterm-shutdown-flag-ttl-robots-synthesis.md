# SIGTERM shutdown, NODE:SHUTDOWN TTL, and the ROBOTS.md synthesis

Three items, left open by `20261114T233000Z-supervisor-review-leftovers-fixed.md`.
Paths are under `source/` unless noted.

## 1. `down.py` now shows the Engine's shutdown in `supervisor.md`

Cause: the image runs `tini -- python entrypoint.py`. tini signals only its
direct child, `docker/entrypoint.py`. That script had no handler, so Python
died on SIGTERM at once, tini exited, and the kernel killed the canvas before
the Engine ran `shutdown()`. The Engine had no SIGTERM handler either, and the
atexit backstop does not run on a signal death.

Fix:
- `docker/entrypoint.py`: `StopForwarder` handles SIGTERM / SIGINT / SIGHUP by
  sending SIGTERM to the canvas process only. Redis, Xvfb, and Selkies stay up
  while the Engine shuts down (it still needs Redis). It waits, and kills the
  canvas after `SAMDESK_CANVAS_STOP_TIMEOUT` (25 s). A stop that arrives before
  the canvas started skips the rest of start-up.
- `docker-compose.yml`: canvas `stop_grace_period: 30s` (longer than the
  entrypoint timeout, so the entrypoint decides, not Docker's SIGKILL).
- `engine/samdesk_engine/engine.py`: `request_stop()` only sets an Event (safe
  from a signal handler or any thread; never calls Dear PyGui).
  `install_signal_handlers()` (main thread only, idempotent) maps SIGTERM to
  it. `step()` returns False once it is set, so `run()` leaves its loop and
  `shutdown()` runs on the frame thread: panels, then `stop_services()`.
  `run()` installs the handler, skips `boot()` if a stop came during graph
  load, and restores the previous handler when it returns. `stop()` sets the
  flag too. `samdesk_canvas.main` installs the handler before
  `start_services()`.
- `ExecutionEngine.kill_all` logs `Stopped <endpoint> unique_id=... pid=...` per
  back-end before the existing `Stopped N back-end process(es)` line.

Docker check: `up.py` rebuilt, `samdesk-canvas` went healthy, and both factory
BEs launched (pids 147, 149, children of Engine pid 24). `down.py` took 2.8 s.
`supervisor.md` in session `2026-11-14T23-45-14Z` now ends with:

```
Supervisor stopping
Stopped CursorRemoteFactory unique_id=0f61211e-... pid=147
Stopped CursorCloudFactory unique_id=6bc7f0f0-... pid=149
Stopped 2 back-end process(es)
```

Each BE's `.md` ends with `[supervisor] stop requested` and an exit banner
(`exit_code=-15`, the process-group SIGTERM).

## 2. `NODE:SHUTDOWN` flags expire

- `samdesk_contracts.node_runtime.request_shutdown(client, uid=None, *, ttl=SHUTDOWN_FLAG_TTL_SEC)`
  writes the per-node and global flags with `EX 60`. A node checks every 5 s
  (`HEARTBEAT_INTERVAL_SEC`), and a swept orphan gets 6 s, so a live node sees
  the flag well before it expires. `SHUTDOWN_FLAG_TTL_SEC` is exported from
  `samdesk_contracts`.
- Early deletes: `NodeRuntime.stop()` deletes its own flag with its `NODEHB`;
  `ExecutionEngine.kill` / `kill_all` call `clear_shutdown` once the process is
  confirmed gone (a survivor keeps its flag until the TTL); the reaper clears it
  on a natural exit. Flags from start-up cleanup, untracked kills, and other
  hosts' nodes live out the TTL, because nothing here can see those exit.
- `source/contracts/redis/supervisor.md` documents the TTL and the deletes.

## 3. ROBOTS.md synthesis (the human owner asked for it)

Rewrote `docs/robots/ROBOTS.md` against the code, using every 20261113T* and
20261114T* card: the in-process Supervisor (new `### Supervisor` section under
the Engine: lock, take-back vs takeover, standby, start-up cleanup, Job Object
and process-group tree kill, shutdown paths), the package layout and import
rules, `samdesk_ui.board.PollBoard` and the board nodes (TestDispatcher added,
PRManager removed), `wire.claims`, `offload`, `redis_connect` timeouts, one BE
per graph member and the graph-switch keep rule, graph load / save safety,
`WorkUndelivered`, `fixes_pr`, cancel retry, root `pytest.ini`, the widened
fence and auto `redis` mark, CI `tests.yml`, the 13 known Windows failures, log
sessions per Engine start, the compose network split, server request limits,
`launch.py` restart, `refresh.py`, `OP_*` scoping, and trace redaction. Pin
kinds were also stale (GIT / POLL / WILDCARD); they are now GH and WHEN, as
`samdesk_ui.cables` has them. Pulse's timer (`TIMER_SEC`, `TIMER_ON`) was
missing. No board card was deleted.

## Tests

- New `tests/test_engine_sigterm.py`: SIGTERM after `start_services()` with a
  real BE only sets the flag; `run()` then stops the Supervisor, kills the BE,
  releases the lock, and `supervisor.md` has `Supervisor stopping` followed by
  the per-BE line; the handler is restored. Install is main-thread only. A
  `canvas` test raises SIGTERM from a panel's `on_frame` and checks the loop
  ends and panels shut down. Entrypoint forwarder: forwards, a stop before the
  canvas started still reaches it, an overstaying canvas is killed. Compose
  grace > entrypoint timeout.
- New `tests/test_shutdown_flag_ttl.py` (real Redis on 6390): TTL on both flags,
  the TTL outlives several node checks, a runtime sees the flag and deletes it
  on stop, the sweep flags with a TTL, a killed BE and a stopped Supervisor
  leave no flag, an untracked kill flags with a TTL.
- `test_backend_singleton.py`: the fake Redis records every key set
  (`ever_set`), because `kill_all` now clears the flag of a process it confirmed
  gone. `test_supervisor_in_engine.py::test_engine_shutdown_kills_its_backends`
  now asserts the flags are gone after shutdown.
- Full suite on Windows (Redis on 6390), before: 13 failed, 1149 passed,
  1 skipped. After: 13 failed, 1163 passed, 1 skipped. The 13 are the same
  known failures both times: `test_canvas_harness::test_delete_key_removes_the_member_from_the_model`,
  two in `test_selection`, `test_modules::test_make_module_saves_selection_and_drop_recreates_it`,
  and 9 zoom-2.0 cases in `test_node_layout`.

## Not done / notes

- `NodeRuntime._loop` still stops a node on any single Redis exception (the
  last question in item 3 of `supervisor_singleton_and_shutdown_robustness.md`).
- Compose still sets `SAMDESK_CANVAS_ROOT`; nothing reads it.
- Root `README.md` (human-owned) still names `ensure_supervisor_running()`.
- A SIGTERM handler is also installed when the Engine runs on the desktop. On
  Windows nothing sends SIGTERM there; closing the window and Ctrl+C work as
  before.
