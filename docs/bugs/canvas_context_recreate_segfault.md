Status (2026-11-13): mitigated, not fixable here (upstream Dear PyGui). The mitigation is in place: `tests/conftest.py` adds `pytest.mark.forked` to every `canvas` test when `os.fork` exists, `pytest-forked` is in `source/requirements-dev.txt` for non-Windows, and `test_each_context_cycle_gets_its_own_live_pump` is skipped off Windows (`tests/test_frame_pump.py:149`). Windows is unmitigated and does not show the crash. Both test files still cite the old path `Docs/Bugs/canvas_context_recreate_segfault.md`.

# Canvas tests segfault when a process boots a second DPG context

Seen 2026-09-24 in a cloud VM (Ubuntu 24.04, Python 3.12, Xvfb, Mesa
llvmpipe) and reproduced the same day inside the `samdesk-canvas` container
(Python 3.13, Dear PyGui 2.3.1, Mesa 25.2 llvmpipe).

## Symptom

Any test module that boots `CanvasHarness` more than once per process dies
with `Fatal Python error: Segmentation fault` (sometimes `Aborted`) in
`dpg.render_dearpygui_frame()` on the first frame of the second boot.
`tests/test_max_depth.py` crashed 3 of 3 runs.

## Cause

Heap corruption inside Dear PyGui / the OpenGL stack when a viewport context
is destroyed and another is created in the same process. Under gdb, glibc
reports `malloc(): unaligned tcache chunk detected` from
`ImGui_ImplOpenGL3_CreateDeviceObjects` on the second context's first frame,
so the damage happens earlier and the new context trips over it.

- The catalog's static icon textures make it near-certain: with the sidebar's
  textures removed, five canvas boot cycles passed 4 of 4 runs; with them,
  almost every run crashed.
- Bare viewport cycles with no textures also crash, less often:
  `test_each_context_cycle_gets_its_own_live_pump` (four contexts) failed
  5 of 25 runs.
- Teardown order does not matter. Deleting textures first, rendering extra
  frames, `stop_dearpygui()`, sleeping between boots, and softpipe instead of
  llvmpipe all still crashed.

Not fixable in SamDesk code; it is an upstream Dear PyGui issue.

## Mitigation (in place)

`tests/conftest.py` forks every `canvas` test into its own child process on
POSIX (`pytest-forked`, in `requirements-dev.txt`), so no process ever creates
a second viewport context. The frame-pump test that cycles contexts on purpose
is skipped on Linux; `test_reset_clears_callbacks_and_rearms` still covers the
reset within one context.

Not seen on Windows, where fork is unavailable and tests still share one
process.
