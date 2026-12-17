Status (2026-11-14): item 1 fixed on dev by folding the Supervisor into the Engine. The lock (`SUPERVISOR:SINGLETON`, value `<host>:<pid>:<nonce>`) and `SUPERVISOR:ALIVE` are written in one Lua call (`source/engine/samdesk_engine/supervisor/redis_bus.py`, `acquire_lock`); refresh and release compare the token first; only a lock whose pid is dead on this host is taken over early; `ExecutionEngine.kill_all` stops only its own registry. Tests: `tests/test_supervisor_in_engine.py`. Item 2 (POSIX process group) fixed on dev 2026-11-14: BEs start with `start_new_session=True` and stops signal the group (`process_registry.py`; see `in_engine_supervisor_review_leftovers.md` item 5). Item 3 (`NODE:SHUTDOWN:<uuid>` never expires) fixed on dev 2026-11-14: `request_shutdown` sets the flag (per-uid and global) with `EX 60` (`SHUTDOWN_FLAG_TTL_SEC`, twelve heartbeat checks); `NodeRuntime.stop()` deletes its own flag with its heartbeat; `ExecutionEngine.kill` / `kill_all` call `clear_shutdown` once the process is confirmed gone, and the reaper does on a natural exit. Tests: `tests/test_shutdown_flag_ttl.py`. The "one slow ping stops every node" question at the end of item 3 is still open. The file paths below now live in `source/engine/samdesk_engine/supervisor/` (`engine.py` is `executor.py`).

# Supervisor robustness: singleton startup window, process-tree kill, shutdown keys

Found 2026-11-13 in a read-only sweep. Deferred: all three are about how the
Supervisor owns and stops processes, which the refactor reshapes.

## 1. Singleton lock is taken before ALIVE is set, and stop() deletes ALIVE unconditionally

What goes wrong. `python -m supervisor` takes the singleton with
`SET SUPERVISOR_SINGLETON NX EX 10`
(`source/canvas/supervisor/__main__.py:62`,
`source/canvas/supervisor/redis_bus.py:73-91`), then builds `ExecutionEngine`
and `SupervisorServer`, and only `server.start()` sets
`SUPERVISOR:ALIVE` (`__main__.py:68-74`, `stream_server.py:78-83`). In that
gap the lock exists but ALIVE does not. `acquire_supervisor_singleton` treats
"lock held and ALIVE missing" as a stale lock and steals it with a plain
`SET` (`redis_bus.py:86-91`). A second Supervisor started in that window takes
over a lock whose owner is healthy and still booting.

`SupervisorServer.stop()` then does `clear_supervisor_alive` with no ownership
check (`stream_server.py:98-101`), and so does the signal handler in
`__main__.py:80-86`. The Supervisor that lost the lock exits through the same
path (`__main__.py:88-93`: `server._stop` set by the heartbeat loop at
`stream_server.py:111-117` -> `_shutdown`). That path also runs
`engine.kill_all()`, whose second half scans every `RUNNINGNODES:*` key and
asks every uid to shut down, "a hash with no registry entry may still be a
live process" (`source/canvas/supervisor/engine.py:219-246`). In the
overlap those keys include the new Supervisor's nodes.

Trigger. Two launches inside the boot gap: the Supervisor panel's "start be"
while another canvas or a manual `python -m supervisor` is still starting
(`ensure_supervisor_running` only spawns when `backend_ok()` is false,
`supervisor_client.py:336-341`). The ALIVE TTL is 5 s and the singleton TTL
10 s (`redis_bus.py:24-25`), so a heartbeat stalled for more than 5 s (the
Redis calls have no timeout, see
[blocking_io_on_the_ui_thread.md](blocking_io_on_the_ui_thread.md)) opens the
same window.

Impact. Two Supervisors briefly, then the loser tears down the winner's ALIVE
key and its node processes. For up to `ALIVE_TTL_SECONDS / 2` (2.5 s) the
winner is invisible to `backend_ok()`, which is exactly the check that makes
the canvas spawn another one.

Direction. Set ALIVE (with the owner token as its value) in the same step as
the lock, or make the lock the liveness record (value = owner, short TTL,
refreshed by the heartbeat) so there is one key. `clear_supervisor_alive` and
`release_supervisor_singleton` delete only if the value is still ours (compare
and delete in one `EVAL`). `kill_all` stops only processes in its own
registry. Add a test that boots two Supervisors against a fake Redis.

## 2. On Linux, terminate() reaches only the direct child

What goes wrong. `launch_spec` starts a BE with `subprocess.Popen(...)` and no
process group (`source/canvas/supervisor/process_registry.py:206-250`; only
`CREATE_NEW_PROCESS_GROUP` on Windows). `_shutdown_one` on Linux calls
`proc.terminate()` and then `proc.kill()` on that one pid
(`process_registry.py:182-205`). Windows uses `taskkill /T`, which takes the
tree (`108-115`). `grep` finds no `start_new_session`, `setsid`, or `killpg`
anywhere in `source/`.

Trigger. A BE that spawns a long-lived child (a tunnel, a CLI, a shell
wrapper) and is stopped from the Supervisor panel or by KILLREQUEST: the BE
dies and the grandchild is reparented to init and keeps running, holding its
ports and files.

Impact. Currently latent: the shipped BEs only run short `subprocess.run`
calls (`CloudFactoryManager/runtime.py:233`; `IssueBuilder` is a front-end).
Any BE that starts a child process will leak it on Linux, which is the
container the stack actually runs in.

Direction. `Popen(..., start_new_session=True)` on POSIX and `os.killpg` for
terminate and kill, so Windows and Linux both stop the tree. Add a test that
launches a BE which forks a sleeper and asserts it is gone after `stop`.

## 3. NODE:SHUTDOWN:<uuid> keys never expire and are never cleared

What goes wrong. `request_shutdown(client, uid)` does a plain
`SET NODE:SHUTDOWN:<uid> 1` with no TTL
(`source/contracts/samdesk_contracts/node_runtime.py:135-140`). It is called
on every kill (`source/canvas/supervisor/engine.py:179-246`,
`supervisor_client.py:286-296`). `clear_shutdown` (`143-147`) is exported from
`samdesk_contracts/__init__.py` and has no callers. Each launched-then-killed
node leaves one key behind.

Trigger. Launch and kill nodes repeatedly in one container lifetime.

Impact. Low. A uuid is not reused, so a stale key cannot stop a later node,
and Redis persistence is off, so a container restart clears the set. It is a
slow leak and noise in Redis Insight. The global `NODE:SHUTDOWN` key (no uid)
is never set by any caller today, but if it were, nothing would clear it and
every NodeRuntime would stop for good.

Direction. `SET ... EX <grace>` in `request_shutdown`, or have the Supervisor
call `clear_shutdown` once the process is confirmed gone. While in this code:
`NodeRuntime._loop` stops a node on any Redis exception
(`node_runtime.py:266-275`, "redis unreachable"), so when timeouts are added
to `redis_connect` decide whether one slow ping should stop every node, or
whether it needs a few consecutive misses.
