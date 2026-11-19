# Back-end launch fails silently when the session log folder is gone

Found 2026-11-18 while building the `mux-build` graph over MCP.

## What happened
Something on the host deleted every git-ignored file in the checkout (most likely a `git clean -fdx`), including `output/logs/` with `CURRENT` and the live session folder. The bind-mounted canvas container kept running. After that:
- adding a CursorCloudFactory (with `add_node`, the same path as a catalog drop) never started its back-end. `supervisor_status` listed no back-ends, and `describe_graph` reported "its back-end is not running";
- `get_logs` answered "No log session yet: output/logs/CURRENT is missing", so the failure left no trace anywhere an operator or agent could read.

A `docker restart samdesk-canvas` began a new session, and the back-end then launched at once.

## Expected
- If the session folder disappears, the Engine recreates it (or begins a new session) before the next log write or back-end launch, instead of failing.
- A failed back-end launch is visible: an `ENGINE:STATUS` warning, a line in `canvas.md`, and a `last_error` in `read_node` for that member.

## Where to look
- The Supervisor's launch path opens the back-end's log file in the session folder (`samdesk_engine.supervisor`, `samdesk_contracts.log_session.session_log_path`).
- `samdesk_engine.services.attach_session_log`.
