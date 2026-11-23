# Frame-pump tests wait for ticks

## Issue

The canvas job on the input/output rename (run 45253272670) failed one test: `tests/test_frame_pump.py::test_late_registration_reaches_callbacks_registered_earlier`. It counted 11 ticks and wanted 18. The cable rename does not touch `frame_pump`. The same file has failed this way before on a long Xvfb run (`test_unregister_stops_only_that_callback`, `test_registration_after_the_first_frame_still_ticks`, `test_registration_before_the_first_frame_ticks_every_frame`). Xvfb has no vsync, so `render_dearpygui_frame` can return before the pump callback runs, and a fixed frame count under-counts ticks.

## Change

The minimum-tick checks in `tests/test_frame_pump.py` use `render_until` (already used by the failing-callback test: 2 s / 400 frames). A later registration still has to keep the earlier callback draining: the wait ends only when the first counter reaches 18 and the second reaches 8. After `claim()`, the test still renders a fixed count and asserts the self-armed chain does not tick.

## Notes

Three local Xvfb runs of `tests/test_frame_pump.py`: 7 passed, 1 skipped (the Linux context-recreate skip). `docs/robots/ROBOTS.md` was not edited.
