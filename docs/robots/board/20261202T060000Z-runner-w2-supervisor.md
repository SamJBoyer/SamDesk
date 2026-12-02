# Runners W2: Supervisor manages graph runners

## Issue

#497, wave 2 of the graph runners project (#492). The in-Engine Supervisor gains a second process type, the graph runner, keyed by graph name, and serves the Supervisor half of `source/contracts/redis/runner.md`. The runner process itself (`python -m samdesk_runtime.runner`, #496) did not exist yet; the Supervisor was built and tested against a stub runner.

## Change

New in `source/engine/samdesk_engine/supervisor/`:

- `running_set.py`: `RunningSet` over `graphs/RUNNING` (one graph name per line, sorted, atomic write; comments, blanks and names `check_graph` refuses are skipped). `default_graphs_dir()` = `SAMDESK_GRAPHS_ROOT` or worktree `graphs/` (same rule as the canvas's `graph_model.graphs_dir`, which the Supervisor may not import). `SAMDESK_RUNNING_FILE` overrides the file alone. Gitignored like `graphs/CURRENT`.
- `runners.py`: `RunnerManager` (runner table, running set, runner-owned back-ends, restart policy), `RestartPolicy` (backoff 1, 2, 4, 8, 16, cap 30 s; 5 restarts; a 60 s run resets the count), `RequestFailed(code, detail)`, `default_runner_command(graph)`, `redis_now_ms`, `write_empty_graph`.
- `runner_server.py`: `RunnerServer` with three threads, `samdesk-supervisor-lifecycle` (boots the running set after the start-up cleanup, then serves `RUNNER:LIFECYCLE`), `samdesk-supervisor-backend` (serves `RUNNER:BACKEND`; separate so a lifecycle `reload` can wait for a runner that re-`ensure`s meanwhile), `samdesk-supervisor-runners` (`monitor_once` every 0.5 s). `serve()` = parse (error reply when the id is usable) → deadline on Redis `TIME` (`expired`, not run) → handler → one reply (`EXPIRE 60`) → `XACK`. Groups `supervisor` created at `0`.

Changed:

- `process_registry.py`: the Popen / Job Object / log-banner half of `launch_spec` is now `launch_process(command, *, name, unique_id, env, log_path, cwd, parameters)`; `launch_spec` builds the back-end env and calls it (behaviour unchanged). `stop_process_tree(entry, grace)` wraps `ProcessRegistry._shutdown_one` for processes kept outside a registry.
- `executor.py`: `ensure(endpoint, parameters) -> (unique_id, launched)`; `launch` returns `ensure(...)[0]`, so `LAUNCHREQUEST` is unchanged and `RUNNER:BACKEND ensure` uses the same code. `is_running(uid)`.
- `cleanup.py`: `sweep_runner_keys(client)` deletes `RUNNER:HB:*`, `RUNNER:STATE:*`, `RUNNER:MEMBER:*`, `RUNNER:GRAPHS` and returns live same-host runner pids as `Orphan`s; `Supervisor._settle` kills them with `reap_orphans(..., grace=0)` (no shutdown flag for runners).
- `service.py`: `Supervisor(redis_url=None, *, graphs_dir, running_file, runner_command, restart_policy, runner_stop_grace, runner_heartbeat_grace, runner_monitor_interval)`; attributes `runners` (`RunnerManager`) and `runner_server`; `wait_ready` also waits for the running-set boot; `runner_status()`. Stop order: LAUNCH consumer, runner threads, `runners.close()` (control `stop` to all, 5 s grace, tree kill, delete runner keys and `RUNNER:GRAPHS`, file kept), `engine.close()`. Lock loss: `runners.kill_processes()` (no Redis writes), then `engine.close()`.
- MCP `supervisor_status` (`mcp/workspace.py`, `tools.py`): new `runners` array from `Supervisor.runner_status()`; a standby Engine falls back to `RUNNER:GRAPHS` + `RUNNER:HB:*` (no uptime or back-ends).
- `tests/conftest.py`: autouse `_isolate_running_set` sets `SAMDESK_RUNNING_FILE` to the test's tmp dir, so a developer's `graphs/RUNNING` never spawns runners in tests.

Docs: `supervisor.md` new "Graph runners" section and start-up cleanup step 3; `runner.md` status line, spawn env (adds `SAMDESK_GRAPHS_ROOT`, cwd, inherited env), the restart policy, and the one addition below; `redis/README.md` family line; MCP README.

## runner.md correction (call-out)

The Supervisor writes two `RUNNER:*` things the key table gives to the runner: on giving up on a crashing graph it appends a `status` event (`status=failed`) to `RUNNER:EVENTS:<graph>` and sets `status=failed` on `RUNNER:STATE:<graph>` if that hash exists. runner.md said the graph "shows `failed`" without saying who writes it; nobody else can, since the runner is dead. Also added `SAMDESK_GRAPHS_ROOT` to the spawn env so the runner reads the graph file from the directory the Supervisor checked. No field, key or op changed.

## What #496 (the runner) must match

- Started as `python -m samdesk_runtime.runner --graph <name>`, cwd `source/`, stdout/stderr already going to `SAMDESK_LOG_PATH`. `runner_id` comes from `SAMDESK_RUNNER_ID` (never generate one). Graph file: `$SAMDESK_GRAPHS_ROOT/<name>.json`. Redis: `REDIS_URL`.
- Heartbeat `RUNNER:HB:<graph>` (`protocol.Heartbeat`, `EXPIRE 15`, every 5 s) carrying that `runner_id`, first beat within 15 s of start, or the Supervisor kills the tree as hung and restarts it. Its `status` field is what `supervisor_status` shows.
- Create group `runner` on `RUNNER:CONTROL:<graph>` at `$` before the first beat is a good idea: a control `stop` written before the group exists is never seen (the Supervisor then kills after 5 s, which is still correct).
- Control `stop`: delete STATE / MEMBER / HB, reply, exit 0 within 5 s. Control `reload`: reply `{"members", "errors"}` within the control timeout (10 s, less when the lifecycle deadline is closer); re-`ensure` freely meanwhile (served on another thread).
- `ensure` replies `unknown_graph` before the graph is in the running set; the Supervisor adds it before spawning, so a runner's start-up `ensure`s are fine. `conflict` and `failed` (unknown endpoint) should become `error` events, not exits.
- Any exit the Supervisor did not ask for counts as a crash, including exit 0.

## Tests

`tests/test_supervisor_runners.py` (16; stub runner `tests/runner_stub.py` speaks heartbeat, control, and back-end requests; knobs `STUB_CHILD`, `STUB_ENSURE`, `STUB_HB_INTERVAL`): running-set file and backoff (no Redis); start / repeat start / reload / stop / repeat stop / reload when not running; `unknown_graph` vs `create`; stop stops back-ends; reload while the runner re-ensures; crash kills the grandchild, deletes the dead heartbeat, keeps member hashes and the back-end, restarts and re-finds it (`launched: false`); repeated crashes give up as `failed` with the back-end kept and an event, and `start` retries; a hung runner (no heartbeat) is killed; the running set survives a Supervisor restart; boot marks a missing graph file failed; start-up cleanup kills a same-host runner orphan and drops `RUNNER:*` keys but spares another host's pid; expired lifecycle and back-end requests are answered `expired` and not run; bad version / bad request replies; conflict across graphs, release, unknown graph, unknown endpoint; `runner_status` and MCP `supervisor_status` (in-process and standby).

Windows, repo `.venv`, throwaway Redis on 6394: `pytest tests/test_supervisor_runners.py tests/test_supervisor_in_engine.py tests/test_supervisor_resilience.py tests/test_backend_singleton.py tests/test_shutdown_flag_ttl.py tests/test_package_boundaries.py tests/test_runner_contract.py tests/test_runtime.py tests/test_engine_sigterm.py tests/test_node_runtime.py` 170 passed. `pytest -m "not canvas" --ignore=tests/test_task_stage_face.py --ignore=tests/test_mcp_tools.py --ignore=tests/test_mcp_server.py` 1198 passed, 1 failed (`test_wire_contract::test_prompt_payload_inlines_picture_bytes`: `cursor_sdk` not installed, as in W0/W1), 8 skipped. The ignored files need `PIL` / `anyio`, which this venv lacks; CI has them.

## Gotchas

- On Windows a venv `python.exe` is a launcher; the runner's heartbeat pid is its child, not the pid the Supervisor spawned. Compare heartbeat pids with heartbeat pids.
- The Supervisor's Redis client has a 5 s socket timeout, so reply waits poll in 1 s blocks (`RunnerManager.await_reply`).
- A back-end the canvas launched with `LAUNCHREQUEST` belongs to no graph; a runner's `ensure` for the same `(endpoint, MEMBER_ID)` adopts it. Only runner-owned back-ends count for `conflict` and are stopped by lifecycle `stop`.
