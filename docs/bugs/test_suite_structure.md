Status (2026-11-13): item 1 addressed on dev: `.github/workflows/tests.yml` runs `pytest -m "not canvas"` and `pytest -m canvas` under Xvfb, each with a Redis service on 6390, on pull requests and pushes to `dev`. Not yet run on GitHub; the canvas job's apt list may need adjusting. Items 2 and 3 (image tooling, duplicate tests) and moving tests into per-package folders are not done.

# Test suite structure: CI runs three files, the canvas image cannot run pytest, and several tests repeat each other

Found 2026-11-13 in a read-only sweep. Deferred: reorganize the suite as part
of the structural refactor, so tests move once, with the code they cover.

## 1. CI enforces almost nothing

`.github/workflows/` has two workflows.

- `installer.yml` runs only on pull requests that touch `installer/**`,
  `source/requirements-host.txt`, `tools/scripts/install_desktop_icon.py`, or
  the workflow itself, plus a weekly schedule, tags `v*`, and manual dispatch.
  Its only pytest step is
  `pytest tests/test_ingress.py tests/test_secret_store.py tests/test_docker_stack.py`
  (the "Host-side tests from the installed .venv" step).
- `issue-lifecycle.yml` runs `tools/scripts/issue_lifecycle.py` when a pull
  request into `dev` closes. It runs no tests.

So an ordinary pull request that edits `source/` runs no tests at all, and the
other 84 of the 87 test files (cables, graph model, factory flow, selection, zoom, layout
kit, supervisor) are enforced only if a person runs them.

Direction. Add a `tests.yml` on pull requests and pushes to `dev`:
`pytest -m "not canvas"` on a plain runner, and a canvas job under Xvfb (see
item 2) that runs `pytest -m canvas` serially. Keep the Windows job for the
installer only. Decide which tests are required for merge.

## 2. The canvas image cannot run the canvas tests

`source/requirements.txt` is `dearpygui`, `redis`, `cursor-sdk`.
`source/docker/Dockerfile` installs only that file into `/opt/samdesk`
(`Dockerfile:171-175`). `pytest`, `pytest-forked`, and `pillow` live in
`source/requirements-dev.txt`, so the image has none of them.
`docs/robots/ROBOTS.md` also says not to run pytest inside the live
`samdesk-canvas` container. The canvas tests need a display, a local Redis
server, and fork-per-test on POSIX (a second Dear PyGui context segfaults, see
[canvas_context_recreate_segfault.md](canvas_context_recreate_segfault.md)). On
Linux that currently means starting a throwaway container, installing the dev
requirements from the network each time, and running under Xvfb. Windows
developers run them natively, where three selection tests fail for a platform
reason ([imnodes_selection_symbols_are_linux_only.md](imnodes_selection_symbols_are_linux_only.md)).

Direction. A `test` build target (or a small `Dockerfile.test`) that extends
the canvas image with `requirements-dev.txt` and `redis-server`, runs Xvfb,
and is what CI and `tools/scripts` use, so the Linux path is one command and
needs no network at run time.

## 3. Duplicated coverage to consolidate

Counted by reading; each is a candidate for one shared fixture or one
parametrized test, not an urgent change.

- **WORK-hash dispatch from a ticket.** `tests/test_nodeflow.py::test_t1_dispatch_writes_the_work_contract`
  (line 44), `tests/test_cloudfactory_flow.py::test_ticket_dispatcher_publishes_a_work_hash`
  (line 1581), and `tests/test_humangate_flow.py::test_h5_ticket_dispatcher_leaves_the_ref_empty`
  (line 353) all press a ticket and read the WORK hash back. They assert
  different fields, so merge them into one flow test with the field checks
  in a table.
- **CloudFactory and CloudRemote flow files.**
  `tests/test_cloudfactory_flow.py` is 2755 lines and
  `tests/test_cloudremote_flow.py` is 834. Neither uses `parametrize`. Most of
  the Remote file tests machine selection and one-order-per-machine, which is
  its own behavior. The overlap is the shared base-manager behavior:
  startup failure releases the queue, cancel during retry, restart keeps or
  replays orders, registration waits for the run id. Those could be
  parametrized over the runtime class and moved to a shared module. This is
  not a "mirror" of the whole file.
- **MAX_DEPTH sizing.** `tests/test_max_depth.py` (lines 127-180) and
  `tests/test_ticket_dispatcher_sequence.py` (lines 36-70) both check that
  fewer tickets than `MAX_DEPTH` all land, and that a poll past it stops the
  well from growing.
- **Per-kind pin compatibility** is spread across `tests/test_cables.py`
  (work_order, model, gh, when), `tests/test_folder_cable.py` (folder),
  `tests/test_gh_access_node.py` (`test_git_pins_accept_a_match_and_refuse_work`),
  and `tests/test_pulse_node.py` (`test_when_pins_accept_a_match_and_refuse_gh`).
  One matrix over `PIN_KINDS` x `kinds_compatible` replaces them.
- **`fail_mid_write`** is defined twice: `tests/test_graph_model.py:294` and
  `tests/test_modules.py:46`. Move it to `conftest.py`.
- **`fake_urlopen`** is defined 7 times in `tests/test_human_gate_github.py`
  (lines 51, 80, 123, 148, 182, 204, 602). One fixture that takes a response
  table replaces them.
- **Heavy `dpg` / `MagicMock` mocking** in `tests/test_graph_switch_backends.py`
  (it patches `dpg.get_selected_nodes`, `get_item_alias`, and others, and
  replaces `engine.cables` and the model with `MagicMock`) and
  `tests/test_member_position_sync.py` (patches `de.dpg.*` with lambdas).
  Both can use the real `harness` now; the mocks hide the callback-thread and
  selection problems in
  [dpg_callbacks_race_the_frame_thread.md](dpg_callbacks_race_the_frame_thread.md)
  and [imnodes_selection_symbols_are_linux_only.md](imnodes_selection_symbols_are_linux_only.md).

## 4. Gaps

- **No real-subprocess Supervisor test.** `Popen` is monkeypatched everywhere
  it is touched (`tests/test_log_session.py:141`, `tests/test_secrets.py:118`,
  `tests/test_backend_singleton.py:79` patches `launch_spec`). No test starts
  `python -m supervisor`, launches a BE, kills it, and checks the process is
  gone. That is how the issues in
  [supervisor_singleton_and_shutdown_robustness.md](supervisor_singleton_and_shutdown_robustness.md)
  would be caught.
- **No end-to-end chain with a Switch.** `tests/test_switch.py` covers the
  Switch alone (monkeypatched Redis, `NodeStage.host("Switch")`). The flow
  tests (`test_nodeflow.py`, `test_humangate_flow.py`,
  `test_cloudfactory_flow.py`) never put a Switch between a dispatcher and a
  factory. A chain test (TicketDispatcher -> WorkStage -> Switch -> factory)
  would also exercise the cable lookup that the worker threads use.

Direction. Do the consolidation per area as the code moves, not as a separate
sweep: one shared `tests/support/` for the fixtures above (`fail_mid_write`,
`fake_urlopen`, the factory fakes), then move or merge the files named here.
