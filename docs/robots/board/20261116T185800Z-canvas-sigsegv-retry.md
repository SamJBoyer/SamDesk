# Canvas SIGSEGV gets one retry

## Issue

The canvas job failed `tests/test_work_stage_face.py::test_rows_do_not_paint_a_button_face` with SIGSEGV inside `dpg.render_dearpygui_frame` during a screenshot. The WorkStage listener was blocked in `Event.wait`. The same test passed on the previous run of this branch and on `dev`. Local repeats passed. This is the upstream Dear PyGui crash in `docs/bugs/canvas_context_recreate_segfault.md`, showing up inside a single context.

## Change

`tests/conftest.py` runs a forked canvas test again once when the child dies with signal 11. An assertion failure is not retried. A second segfault still fails the test.

## Notes

`docs/robots/ROBOTS.md` was not edited.
