# Canvas tests segfault when a process boots a second DPG context

Seen 2026-09-24 in a cloud VM (Ubuntu 24.04, Python 3.12, Xvfb, Mesa
llvmpipe with and without `LIBGL_ALWAYS_SOFTWARE=1`), on `dev` before any
layout-kit change.

Every canvas test module that boots `CanvasHarness` more than once per process
dies with `Fatal Python error: Segmentation fault` inside
`CanvasHarness.boot` → `pump` → `dpg.render_dearpygui_frame()` on the second
or later boot. The first context always renders. It is intermittent: the same
file passes on some runs (`test_git_node.py`, `test_canvas_harness.py`,
`test_humangate_flow.py` each passed within a few retries), and files with
many boots (`test_nodeflow.py`, `test_max_depth.py`) almost never finish.

Not reproduced yet inside the `megadesk-canvas` container. Workaround for
checking a change: run one test file per process and retry on a segfault.
`tests/test_node_layout.py` boots one `NodeStage` per module, so it is not
affected when run on its own.
