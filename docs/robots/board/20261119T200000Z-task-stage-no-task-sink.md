# TaskStage dropped WORK_ORDER-mode orders: stale TASK sink snapshot

## Issue

Part of #431. PR #443 merged while its canvas job was red, and every canvas run after that failed `tests/test_issue_selector_modes.py::test_work_order_mode_fires_when_after_the_order` with `HarnessTimeout` waiting for the work stage to deliver the package. The canvas log was `TaskStage: no TASK sink — order <id> not forwarded`. Teardown then logged `TaskStage: unreadable WORK signal — I/O operation on closed file` (`OSError: [Errno 9] Bad file descriptor` from `TaskStage._pump` → `FieldInbox.drain` → Redis pubsub `get_message`).

## Root cause

Not a WHEN hold. In that test TaskStage's WHEN pin is open, so the order is forwarded on arrival. The listener runs off the frame thread and reads `CableGraph._sinks_snapshot`. That copy was published only at the end of `tick`. `attach_factory` seats the TASK cable after `drop(CursorCloudFactory)` has already pumped its settle frames, and this test clicks without another frame. Issue Selector dispatches on the frame thread (live cables, so the order reaches TaskStage). TaskStage's worker still sees the previous snapshot, which has no TASK sink, consumes the order, and faults. The other WORK_ORDER tests pump via `wait_for_widget` after `attach_factory`, so their snapshot already includes the factory.

The teardown line is separate. `shutdown` closed the pubsub and then joined the pump. `get_message` raised `ValueError: I/O operation on closed file`, and `_pump` logged it as an unreadable signal. `FieldInbox.drain` already swallows a bad payload, so that `ValueError` was the closed socket.

## Change

- Seating or cutting an addressing cable (`work`, `why`, `work_order`, `task`) publishes `_sinks_snapshot` immediately, on the frame thread. `tick` still publishes, so a widget that vanishes without a delink drops out. Workers still do not call Dear PyGui. A re-entrant publish from `_live_addressed_sinks` forgetting a dead link returns; the outer publish writes the copy.
- `TaskStage.shutdown` sets the stop flag and joins the listener before `_drop_connection` closes the pubsub. If `drain` still raises `ValueError` or `OSError` after stop, `_pump` returns without logging. A closed socket while the stage is still up is re-raised so `_listen` reconnects, instead of being labeled an unreadable signal.

## Notes

`docs/robots/ROBOTS.md` was not edited. It still says the snapshot is what `addressed_sinks` returns off the frame thread, and that `tick` is what publishes it. Headless pytest: 1092 passed. Canvas pytest under Xvfb: 373 passed, 1 skipped (the known Dear PyGui context skip). One full canvas run also failed `test_registration_before_the_first_frame_ticks_every_frame` (26 ticks, wanted about 30); that test passed alone eight times and the full canvas run passed on the next try. It is the same frame-pump timing miss a long Xvfb run has hit before, and this change does not touch the pump. `test_issue_selector_modes.py` and `tests/test_task_stage_release.py` each passed 12 times in a row.
