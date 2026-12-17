# Issue Selector WHEN test waits for the task-cable snapshot

## Issue

Canvas CI on #443 failed `test_work_order_mode_fires_when_after_the_order`. The log was `TaskStage: no TASK sink — order … not forwarded`. The hash was published, and WHEN saw it, but the stage never handed it to the factory.

## Change

The test now pumps two frames after the factory and WHEN cables are seated, and only then clicks the ticket.

TaskStage's listener reads addressed sinks from the snapshot taken at the end of the last frame (`CableGraph.addressed_sinks` off the frame thread). `attach_factory` seats the task cable and subscribes, but that cable is not in the snapshot until a frame runs. A click in that gap publishes an order the stage cannot forward. The other work-order tests pump (via `wait_for_widget` or `signal_poll`) after `attach_factory`, so they did not hit this. This one cabled WHEN and clicked immediately.

## Notes

`docs/robots/ROBOTS.md` was not edited. The test passed three times on its own, with `test_work_order_mode_writes_the_target_as_ref`. The product path is unchanged.
