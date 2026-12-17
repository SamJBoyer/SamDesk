# Task stage: WorkStage renamed, WHEN releases the TASK

## Issue

Part of #431, wave 1. The stage that joins a work order with a model was named WorkStage. Wave 2 adds a different node titled Work Stage, with the internal name WorkOrderStage, so the old name has to move first. WHEN on this stage was only a flash. It needs to be the release.

## Change

- Package `source/nodes/TaskStage`, catalog name `TaskStage`, title `TASK STAGE`. Modules are `task_stage_app`, `task_stage_node`, `task_stage_actions`. Pins stay WHEN, MODEL, WORK_ORDER in and TASK out.
- `canonical_node_name` maps both `WorkStage` and `work_stage` to `TaskStage`. A graph saved under either name loads as TaskStage (`tests/test_legacy_aliases.py`). Do not add a node whose name is `WorkStage`. The later stage is `WorkOrderStage`.
- WHEN cabled: the stage holds the newest unsent WORK_ORDER. A newer one replaces an unsent one. WHEN assembles one TASK from that order and the model cabled at release time. A WHEN with nothing held sends nothing, says `nothing` on the face, and stays armed for `ARM_SEC` (2 s). The next order inside that window is the one TASK. One WHEN, one TASK.
- WHEN not cabled: the order is sent on arrival, as before. Cutting a WHEN cable releases an order that was already held, on the listener thread.
- The face shows the held title, or the ref when the title does not fit, and `waiting` while that order is waiting for WHEN. A fault still turns the order row red. The package field `when` stays `now`.

## Notes

`docs/robots/ROBOTS.md` was not edited. Shipped graphs under `graphs/` store `TaskStage`. Headless pytest: 1072 passed. Canvas pytest under Xvfb: 342 passed, 1 skipped (the known Dear PyGui context skip).
