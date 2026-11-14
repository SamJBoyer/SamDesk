# In-Engine Supervisor: no launch after the final kill_all

This came out of a review of the Supervisor-in-Engine fold (2e2ef2c..5de98b7).
The fix is commit 999e3bf.

- The bug: on lock loss, the heartbeat thread ran `kill_all` while the stream thread could still be handling a LAUNCHREQUEST from the batch it had already read. On `stop()` the stream thread can also outlive its 3 s join. A process launched after `kill_all` took its registry snapshot, or between that snapshot and `registry.clear()`, was in no registry, so nothing stopped it when the Engine exited.
- The fix: `ExecutionEngine.close()` sets `_closed` and runs `kill_all`, both under the launch lock. `launch` raises `NodeLaunchError` once closed. `kill_all` now holds the launch lock too. `Supervisor._teardown` and `_lock_lost` call `close()` instead of `kill_all()`. `SupervisorServer._listen_loop` stops handling a batch once `_stop` is set. The remaining messages stay unacked and pending, and the next consumer reads pending first.
- Tests: `tests/test_backend_singleton.py::test_no_launch_after_close` and `::test_stream_batch_stops_handling_once_stopped`. Both fail without the fix.
- Full suite on Windows, before the fix: 13 failed, 1135 passed, 1 skipped. The 13 are the known ImNodes selection and zoom-2.0 layout failures.
- Not fixed, filed in `docs/bugs/in_engine_supervisor_review_leftovers.md`: lock expiry without a rival kills every BE with no recovery; "Send" runs `Supervisor.start()` on the frame thread; "start be" racing shutdown; there is no atexit backstop; Windows grandchildren survive when the BE exits during the grace period.
