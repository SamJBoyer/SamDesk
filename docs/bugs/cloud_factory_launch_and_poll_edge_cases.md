# Cloud factory edge cases: a failed send can orphan a running agent, and the Remote machine refresh stalls the poll loop

Found 2026-11-13 in a read-only sweep. Deferred: both come down to how the
factory tracks "an agent exists" versus "an order has an agent", which the
refactor of the factory managers revisits. Line numbers are as of this note;
`runtime.py` and `manager.py` were being edited by other agents (a
`_bounded` timeout wrapper was added while this was written).

## 1. send() fails after the server accepted the prompt: untracked agent, then a second one

What goes wrong. `_async_launch` creates the cloud agent, tells the manager
(`_notify_agent(agent_id, "")`, which stores a `CLOUDRUN` hash as queued via
the `on_agent` hook), then sends the prompt
(`source/nodes/CursorCloudFactory/CloudFactoryManager/runtime.py:537-550`).
If `send` raises, `_quiet_cancel(agent)` tries to stop the run and the method
raises `AgentStartupError`. Three things make that unsafe:

- `_quiet_cancel` asks `_async_latest_run` for the newest run and passes it to
  `_stop_run` (`runtime.py:1016-1030`). `_async_latest_run` returns `None`
  "before Cursor has opened one", and `_stop_run(run=None)` raises
  `AgentRunError("... cannot be cancelled")` (`_async_latest_run` at `672`,
  `_stop_run` at `704-723`). When
  the failure is a timeout or dropped connection after the server accepted the
  prompt, the run may not be listed yet, which is the same instant the cancel
  runs. The raise is caught and logged at **debug** level
  (`runtime.py:1029-1030`), so nothing at the default level says the agent was
  left running.
- `handle_order` then drops the tracking hash unconditionally:
  `if created: self._drop_run(created[-1])` for both `AgentStartupError` and
  `AgentError` (`source/nodes/CursorCloudFactory/CloudFactoryManager/manager.py:292-301`).
  It does not know whether the cancel worked. With the hash gone, `poll_runs`
  never sees the agent, so nothing follows it, cancels it, or records its PR.
- Then the order goes to `_launch_failed` (`manager.py:333-358`). When the
  error is retryable (the SDK's `is_retryable` hint is kept by
  `_startup_error`, `runtime.py:1003-1016`), the order is retried after
  `retry_after` and calls `agents.create` again: a second agent for one order.
  When it is not retryable (a plain `TimeoutError` is not), the order settles
  as an error, `TicketDispatcher` offers the ticket again as failed
  (`_issue_claims`), and the next click launches a second agent while the first
  may still be working.

Trigger. A `send` that fails after the server has the prompt: the 120 s
`SDK_CALL_TIMEOUT_SEC` now wrapping `agent.send`
(`runtime.py:545`, `_bounded` at `364-374`), a connection reset mid-response,
or a 5xx that Cursor served after queuing the run.
`tests/test_cloudfactory_flow.py::test_a_send_failure_cancels_the_run_instead_of_closing_the_agent`
(line `1081`) and `::test_a_send_failure_with_no_run_does_not_close_the_agent`
(`1151`) pin that `close()` is not used as a stop, but not that an agent which
could not be cancelled stays tracked.

Impact. A billable cloud agent that nothing tracks, possibly pushing a branch
or opening a PR, plus a duplicate agent on retry or re-click.
`CursorRemoteFactory` inherits the same launch path, so the same applies to a
local machine's agent.

Direction.

- Keep the run hash when cancel is not confirmed. Mark it `unconfirmed` (or
  keep it queued) and let `poll_runs` reconcile through the agent's run list,
  adopting or cancelling the run once Cursor shows it.
- Make the retry reuse the agent: on a retryable send error, `send` again on
  the same `agent_id` rather than `agents.create`. If the SDK offers an
  idempotency key, key it on `order_id`.
- Log a failed cleanup at warning, with the agent id, and put the agent id on
  the order's settled error so the operator can find it.
- Test: a fake client where `send` raises and `list_runs` is empty at cancel
  time but non-empty a moment later.

## 2. CursorRemoteFactory refreshes machines inline in poll_once

What goes wrong. `CloudRemoteManager.poll_once` calls `refresh_machines()`
before `super().poll_once()`
(`source/nodes/CursorRemoteFactory/CloudRemoteManager/manager.py:226-228`).
`refresh_machines` is throttled to every `MACHINE_POLL_INTERVAL_SEC = 15`
(`manager.py:28`, `78-96`; the next time is set before the call) but the call
itself is synchronous HTTP: up to `_MAX_PAGES = 5` pages, each with an 8 s
timeout (`source/nodes/CursorRemoteFactory/CloudRemoteManager/machines.py:22-24`,
`56-85`, `101`). While it runs, intake of new WORK orders and the run poll
(`poll_orders`, `poll_runs`) do not run, so a cancel or new order waits.

Trigger. A slow or unreachable Cursor workers API.

- Unreachable or hung: the first page times out after 8 s, the exception is
  caught (`manager.py:85-91`), the last list is kept, and the loop is blocked
  about 8 s out of every 15.
- Responding slowly but under the timeout on each of five pages: about 40 s in
  one pass. That is the worst case, not the common one.

Impact. Orders and cancels on a Remote node lag by up to 8 s repeatedly during
an outage, and up to about 40 s when the API is slow. The 8 s timeout is per
socket read, not per request, so a slow trickle can run longer.

Direction. Do the machine refresh on its own thread (or a task on the
runtime's loop) that writes `CLOUDMACHINES`, and have `poll_once` never wait on
HTTP. Put one deadline over all pages instead of a timeout per page.
