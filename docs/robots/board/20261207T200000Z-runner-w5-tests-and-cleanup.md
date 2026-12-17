# Runners W5: the tests run on runners, and the canvas copy is gone

## Issue

#507, wave 5 of the graph runners project (#492), on PR #526 (`codex/headless-canvas-cutover`). The cutover commits there (`dbf1d3d`, `63caf8a`, card `20261204-runner-cutover.md`) removed the canvas model host. They left CI red: 61 headless and about 130 canvas failures. This card covers finishing the PR: the test migration, the bugs it found, and removing the passive-copy rule.

## Change

- **Tests that poked a view's model** (`node._held`, `node.model.x()`, `list_tickets(tag)`) broke, because a viewer's model is a `SnapshotModel` and its actions return `None`. Each test was handled one of three ways:
  - **Deleted** where a wave-3 headless model test already covered it. Each deletion was checked against the covering test.
  - **Ported** to `ModelHost` where it was not covered (in the node's own test file, importing fixtures from `test_*_models.py`).
  - **Kept as a canvas test** where it checks the view or the wiring.
- **Harness** (`samdesk_canvas.testing.CanvasHarness`):
  - `act(driver, ACTION, **args)` sends a real action request and waits for the reply (`send_request`), then settles the board.
  - `live_model(driver)` returns the model inside an in-process runner (`harness.runner`). It is test-only.
- **Fixtures** (`tests/conftest.py`):
  - `inprocess_canvas` backs `harness` and the Supervisor panel's `panel_harness`. It is a viewer on a real `GraphRunner` running on a thread of the test process, so monkeypatching a node module reaches the runner's model.
  - `wire_pins` settles after each cable, and the new `wait_listening` replaces the view's `ensure_listen`.
  - `attach_model` and `attach_factory` use `act`.
- **Deleted test files:**
  - `test_graph_switch_backends.py` and `test_runner_owned_switch.py`: the canvas's keep / kill / relaunch rules are gone.
  - `test_task_stage_release.py`: covered by `test_stage_models.py`.
  - `test_board_double_hosting.py` and `test_stage_hosting.py`: the canvas copy is gone.
- **Passive-copy rule removed**:
  - `samdesk_contracts.runner.canvas_copy` is deleted. `CanvasCopy` becomes `samdesk_contracts.runner.io_seam.HostIo`, which keeps only `io` / `io_name`.
  - Removed from the models: `set_passive` / `acting_passive` / `_passive_refusal`, the `passive` state key, and the `PASSIVE_NOTE` texts.
  - Removed from `samdesk_ui.board.PollBoard`: the periodic `RUNNER:GRAPHS` check. Removed from `RunnerBinding`: `runner_owned` / `remember_owned` / `passive_reason`.
  - The test-only preview binding (`tests/preview_binding.py`) no longer asks whether a runner owns the graph.
- **Product fixes found by the migration:**
  - **One WHEN pulse made a board poll twice.** The viewer re-emitted the runner's `when` event through `CableGraph.emit`, which also ran the view's pulse handler and sent a second `POLL_REMOTE`. The viewer now calls `CableGraph.flash`, which only lights the cable (`test_issue_selector_sequence::test_one_pulse_polls_once`).
  - **A URL typed without Enter was dropped on capture.** `gh_access_app.read_parameters` (graph and module capture) returned the runner's last published parameters, so the typed URL was lost. It now takes the field's text (`test_gh_access_node::test_capture_takes_the_url_field_as_typed`).
  - **The CableMux harness node** sends its ring position as a `set_parameters` design command, so the file the runner saves keeps it.
- **Recorded, not fixed:** `docs/bugs/viewer_design_and_action_requests_can_reorder.md`. A cable followed at once by a press can reach the runner in the wrong order.

## Tests and CI timing

GitHub Actions on `8ca4bbc` (the migration, before the passive-copy removal), both jobs green:

- **headless:** 1427 passed, pytest step 2m34s.
- **canvas:** 349 passed, 1 skipped, 2 xfailed, pytest step 10m54s. Before: 5m57s on #525's run (job 143767942460), about 397 canvas tests, all node logic in process.

The canvas job is about 5 minutes slower with fewer tests. Each canvas test now starts a real runner and waits for Redis round trips (`settle`), where the old board ran the model on the frame thread. Node logic did move to the headless job, as the issue asked. Making the canvas job faster is a follow-up: share a runner per module, or shorten `settle`.

After the passive-copy removal, in the CI-like Linux container (Python 3.13, Xvfb, Redis 6390):

- **headless:** 1403 passed. 24 tests of the removed rule are gone.
- **canvas:** 348 passed, 1 skipped, 2 xfailed, and 1 failure that passed when rerun alone. That test (`test_cloudfactory_flow::test_a_failed_redis_read_marks_the_link_and_keeps_the_row`) waited 10 s for a 1.5 s runner poll while two suites shared the host, so its wait is now 30 s.

The two xfails are MCP (`test_mcp_demo`, `test_mcp_flagship`: "MCP graph construction needs synchronous runner replies").

## MCP (out of scope)

The list in `20261204-runner-cutover.md` stands. One addition: the nodes' module-level `*_app` action functions return `None` on a viewer (`request` is asynchronous). Wrappers that build a list from the result raise `TypeError`: `cursor_skill_app.list_skills`, `folder_app.list_folders`, `issue_selector_app.list_tickets` and the factories' lists. `gh_access_app.get_remote_status` returns `"None"`. `CanvasHarness.act` is the synchronous path that MCP's `call_action` could reuse.

## What `docs/` now gets wrong (for the synthesis)

- **`docs/robots/ROBOTS.md`, "Tests":**
  - It names `test_graph_switch_backends.py` for "the keep / relaunch rules". The file is gone with the rules.
  - It describes `harness.pump` as enough before asserting. On the viewer, use `settle`, `act` or `wait_until`.
  - It says nothing of `inprocess_canvas`, `act` or `live_model`.
- **`docs/bugs/deleted_node_keeps_backend.md` and `one_backend_per_endpoint_serves_one_member.md`:** they cite `tests/test_graph_switch_backends.py` as the coverage. The canvas no longer kills back-ends; `test_canvas_viewer.py` covers delete = `remove_member`, and `test_supervisor_runners.py` covers the Supervisor's per-member keys.
- **`docs/bugs/test_suite_structure.md`:** it still cites `test_graph_switch_backends.py` for its heavy mocking.

## Open

- The view shims (`MODEL_FIELDS` / `MODEL_METHODS` on PollBoard, the TaskStage `_held` properties, the `_ui_queue` seams) remain for the non-canvas tests that use `offline_preview`. Deleting them means porting those tests to `ModelHost` too.
- `FactoryModel.auto_poll` / `blocking_io` exist only for the preview binding now.
- Close #458 and #466 as superseded, with a link to #526. Not done: it waits for the owner's go-ahead.
