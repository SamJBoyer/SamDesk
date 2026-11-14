# Supervisor folded into the Engine

The human owner decided the Supervisor no longer needs its own process. It used
to run as `python -m samdesk_supervisor`, spawned by
`samdesk_contracts.ensure_supervisor_running()`, and it outlived the canvas so a
canvas crash would not take it down. That cost a Redis handoff, an env-var log
session handoff, and a first frame that waited up to 12 s. Now the Supervisor
is a subsystem of the Engine process and lives and dies with it. Back-ends are
still separate OS child processes. Redis stays standalone.

## Where things live now

`source/supervisor/` is gone, along with its pyproject, `__main__.py`, and the
`samdesk-supervisor` dependency in `source/canvas/pyproject.toml`. The package
is `source/engine/samdesk_engine/supervisor/`:

- `service.py`: `Supervisor`, which the Engine starts and stops. `start()` connects, takes the lock, sweeps stale keys, and starts threads, then returns. It never waits on a process and never raises. It returns False on standby or failure. `stop()` stops the threads, runs `kill_all` (`request_shutdown` first, then the process tree), and releases the lock. `wait_ready()` is for tests. States: `stopped`, `running`, `standby`, `failed`, `lost`.
- `executor.py` (was `engine.py`): `ExecutionEngine`. The singleton check is registry-only, so nothing is adopted. `kill_all` stops only its own registry. Each `RUNNINGNODES` hash gains `host` and `supervisor` (the lock token). These fields are additive; no reader breaks.
- `stream_server.py`: `SupervisorServer` with the stream, heartbeat, and reaper threads. New `owner` / `prepare` / `on_lock_lost` arguments. `stop()` no longer touches the lock.
- `redis_bus.py`: the lock (see below), `connect_handles`, `ensure_consumer_groups`.
- `cleanup.py`: stale-state cleanup (see below).
- `process_registry.py`: unchanged apart from the new `kill_pid_tree(pid)` and the removal of the dead `logs_root` / `supervisor_self_log_path`.

`samdesk_engine/__init__.py` now loads `Engine` lazily (`__getattr__`), so
`import samdesk_engine.supervisor` does not pull in Dear PyGui. I added no
headless `python -m` entry point because neither the tests nor docker need one.

Engine (`engine.py`, `services.py`):
- `start_services()` (only with `start_supervisor=True`): `services.begin_session()` opens a new `output/logs/{session}/` on every Engine start and attaches `canvas.md` to the root logger, with a filter that keeps `samdesk.supervisor` records out. `supervisor.md` is attached to the `samdesk.supervisor` logger. Then the DEV_FLUSH flush, `Supervisor.start()`, and trace sync. The handlers are returned and removed by `end_session`. Before this change, root handlers piled up with every engine in a process.
- `ensure_supervisor() -> bool`: the Supervisor panel's "start be" calls it through `getattr(self.host, "ensure_supervisor")`, on an offload worker. This is not added to the `PanelHost` protocol.
- `stop_services()`: stops the Supervisor, then trace sync, then the log handlers. `shutdown()` calls it after the panels shut down and the context is destroyed, and also when there was never a context.

Contracts: `ensure_supervisor_running` was removed from `supervisor_client.py`
and from `samdesk_contracts.__all__`. `SupervisorClient` stays. The canvas board
and the panel use it over Redis. `CORE_PACKAGE_DIRS` no longer lists
`supervisor`. Wire keys are unchanged: `SUPERVISOR:LAUNCHREQUEST` /
`KILLREQUEST` / `SINGLETON` / `ALIVE`, `RUNNINGNODES`, `NODEEXIT`, and the
`(node_endpoint, MEMBER_ID)` singleton.

## Singleton guard (two Engines on one Redis)

- `SUPERVISOR:SINGLETON` holds the token `<host>:<pid>:<nonce>` with a 10 s TTL. `SUPERVISOR:ALIVE` holds the same token with a 5 s TTL. A single Lua call does `SET NX` on the lock and sets ALIVE (`acquire_lock`), so there is no lock-without-ALIVE window.
- Refresh (every 2.5 s) and release are compare-token Lua calls. An Engine never extends or deletes another Engine's keys.
- If the lock is held and its token names a pid that is dead on this host, it is taken over at once with compare-and-set. A token from another host (the container vs the desktop) cannot be checked by pid, so it is left to expire.
- Inside one process, `_HELD_HERE` tracks the tokens that live Supervisors hold. Without it, a second Supervisor in the same process (the tests) would see the first as a dead earlier generation.
- If the lock is held by a live owner, the Engine goes to `standby`. It logs `Supervisor lock is held by <token> ...` to `supervisor.md`, the UI runs normally, and the holder serves the board's launches. Standby does not retry on its own. The panel's start button retries.
- Lock lost (a refresh finds another token): stop consuming, `kill_all` our own BEs, state `lost`.

## Stale-state cleanup on start

This runs once, right after this Engine takes the lock. Holding the lock means
every `RUNNINGNODES:*` and `NODEHB:*` belongs to a dead Engine.
1. Synchronously, before `start()` returns (`sweep_stale_keys`): for every such uid, set `NODE:SHUTDOWN:<uid>` and delete its `RUNNINGNODES` and `NODEHB` keys. This must happen before graph load, because the board's `_maybe_launch_backend` skips keys that `list_running()` still shows.
2. On the stream thread, before the first `XREADGROUP` (`reap_orphans`): a swept node whose hash `host` is this host and whose heartbeat pid is alive gets up to 6 s (`cleanup.ORPHAN_GRACE_SECONDS`) to obey the flag. After that, `kill_pid_tree(pid)` kills it. A pid is killed only when both the host match and a fresh heartbeat back it up. Records from another host are only flagged. Launches sent meanwhile wait in the stream.

## Tests

- New `tests/test_supervisor_in_engine.py` (real Redis on 6390, real child processes): the Supervisor starts in-process and fast, Engine shutdown kills BEs and clears the keys, start-up clears a dead Engine's lock / keys / orphan pid but leaves another host's pid alone, nothing is adopted, a second Supervisor or Engine stands by and leaves the holder's keys alone, a live foreign-host lock is not stolen, and lock loss stops our BEs.
- `test_package_boundaries.py`: the rules match the new layout. `samdesk_engine.supervisor` may not import dearpygui, ui, or canvas, and may import only itself from `samdesk_engine`. A subprocess import check confirms there is no Dear PyGui or `samdesk_engine.engine` leak. A test checks that `source/supervisor/` does not exist.
- `test_backend_singleton.py`: the two "restarted supervisor adopts the hash" tests now assert the opposite. `kill_all` is registry-only, and the host/supervisor fields are recorded. `test_log_session.py`: the spawn test is replaced by "each Engine start begins its own session; supervisor lines go to supervisor.md only". `test_docker_stack.py`, `test_secrets.py`, `conftest.py`, and `node_harness.py` now use the new paths.
- Full suite on Windows, before: 13 failed, 1124 passed, 1 skipped. After: 13 failed, 1135 passed, 1 skipped. The 13 are the same known failures in both runs: 3 ImNodes selection tests (`test_canvas_harness::test_delete_key_removes_the_member_from_the_model`, and two in `test_selection`), `test_modules::test_make_module_saves_selection_and_drop_recreates_it`, and 9 `test_node_layout` board-node cases.
- Docker: `tools/scripts/up.py` rebuilt the image and `samdesk-canvas` went healthy. `supervisor.md` in the new session shows `Supervisor running in Engine process (lock <container>:24:...)`. Pid 24 is `python -m samdesk_canvas`. Both factory BEs launched as its children (ppid 24) with their member ids, and their `{node}.md` landed in the same session folder. The stack was then shut down with `down.py`.

## Judgment calls / not done

- A standby Engine does not take over by itself when the holder exits. If the holder dies on another host, a new Engine that starts within the lock's 10 s TTL stands by, and its board skips launches because ALIVE belongs to the dead owner until it expires. Press "start be" once ALIVE is gone. In the container case, Redis is new on every container start, so this does not happen there.
- `CURRENT` now points at the newest Engine's session. If a desktop canvas and the container canvas share the bind-mounted `output/`, each writes its own folder, and `CURRENT` follows whichever started last. BE logs use absolute paths, so nothing gets mixed up.
- `supervisor_pid` in `CURRENT` keeps its name. It is now the Engine pid.
- Bug notes updated with status lines: `supervisor_singleton_and_shutdown_robustness.md` (item 1 fixed; 2 and 3 still open), `blocking_io_on_the_ui_thread.md` (start-up block fixed), `worktree_root_follows_installed_supervisor.md`.
- Human-owned docs that are now stale and were not edited: root `README.md` line 76 (`ensure_supervisor_running()`). `docs/robots/ROBOTS.md` needs a synthesis pass. It still describes `python -m supervisor`, `ensure_supervisor_running`, the session handoff ("a new session only when a Supervisor is spawned"), and `source/canvas/supervisor/`. `.cursor/skills/debug_with_logs/SKILL.md` mentions `supervisor_pid`. It is still accurate.
