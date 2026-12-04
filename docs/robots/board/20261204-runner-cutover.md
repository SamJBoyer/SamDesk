# Headless graph runner cutover (#507)

## Ownership

The canvas subscribes to one runner at a time. The runner schedules the graph, persists its design, and asks the Engine's Supervisor to ensure or release back-ends. Switching the viewer changes its Redis subscription. An explicit stop shuts down the graph and its back-ends. Reload keeps a factory back-end following unsettled work.

The developer preview harness binds isolated widgets to local fixtures. Tests covering real viewer behavior attach through the runner protocol. The graph file format and legacy cable aliases are unchanged.

## Regression coverage

`tests/test_runner_cutover.py` starts two runner subprocesses without a canvas and sends an order to a Supervisor-launched factory. It reloads while the order is active, checks process identity and settlement, and checks the GitHub PATCH body for the issue-closing line. Cursor and GitHub are test doubles. A separate panel test drives start, reload, stop and start. The viewer-switch test in `tests/test_canvas_viewer.py` checks stream lengths and back-end identity across a view switch.

## MCP follow-up

MCP still addresses the viewed widgets. The following limitations affect clients after #525.

- `add_node` queues a design change but fails when it tries to read the new member ID before the view exists. Inspect the graph before retrying.
- `call_action` can send an action but cannot return the synchronous model result. List-returning wrappers can raise. A client cannot infer whether a side effect happened from that return value.
- `new_graph` and `open_graph` can return the old graph while the lifecycle request is pending. An unnamed `save_graph` can return before the runner writes. A named save creates a copy while the original remains selected.
- `rename_node` changes the local label. The protocol has no nickname edit to persist it.
- `get_graph`, `describe_graph`, `read_node`, `wait` and the graph resources follow the viewer's snapshot and may lag. Runner faults go to the runner log. Widget error fields can be empty.

## Notes for documentation maintainers

`docs/humans/design.md` describes frame-tick cable delivery and a Supervisor that survives the Engine. Graph models now exchange values inside the headless runner and the in-Engine Supervisor owns the processes. The graph-switch, back-end launch, frontend-poll and test-harness descriptions in `docs/robots/ROBOTS.md` predate this ownership change. The current protocol is in `source/contracts/redis/runner.md`.

## CI timing

The viewer PR's Linux canvas pytest step took 5m57s (job 143767942460). Compare the same step of the cutover run when measuring the change.
