# CI: MCP icon test and boot-splash test

## Issue

PR #415's headless CI job failed on two tests:
- `tests/test_mcp_icon.py::test_handshake_icon_is_the_desktop_mark` compared against `tools/scripts/samdesk.ico`. That file is git-ignored (`.gitignore:84`), so it is absent on CI.
- `tests/test_boot_splash.py::test_paint_splash_covers_the_root_until_a_window_maps` was already failing on `dev`. The ubuntu runner has `Xvfb` but not `xwininfo`, so `splash.window_is_mapped` returned `None`.

## Change

- `test_mcp_icon` now asserts that `mark_path()` is the committed `source/docker/samdesk.ico`. `test_brand_tab::test_committed_icon_is_the_desktop_mark` already checks that file against `install_desktop_icon.write_ico`.
- `test_boot_splash` skips unless both `Xvfb` and `xwininfo` are on PATH.
- The headless job in `.github/workflows/tests.yml` installs `x11-utils`, so the splash test still runs on CI.

## Notes

The canvas job on `dev` (run for e7c029b) also failed once on `tests/test_frame_pump.py::test_unregister_stops_only_that_callback`, and an earlier run failed on `test_registration_after_the_first_frame_still_ticks`. Both pass locally. It looks like a timing assumption in the frame-pump tests under Xvfb. Not addressed here.
