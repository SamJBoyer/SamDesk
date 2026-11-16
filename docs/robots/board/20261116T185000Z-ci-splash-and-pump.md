# CI: splash check and late frame-pump registration

## Issue

The headless job failed `test_paint_splash_covers_the_root_until_a_window_maps` because `window_is_mapped` shells out to `xwininfo` and that package is not on the headless runner, so the check returns None. The same failure is on `dev`. The canvas job failed `test_registration_after_the_first_frame_still_ticks` with 20 ticks after 30 renders. That count drops when `render_dearpygui_frame` returns before the callback runs. A pump armed at frame 1 still produces no ticks.

## Change

The headless job installs `x11-utils` and `xvfb` before pytest. The late-registration pump test waits with `render_until` instead of a fixed frame count.

## Notes

`docs/robots/ROBOTS.md` was not edited.
