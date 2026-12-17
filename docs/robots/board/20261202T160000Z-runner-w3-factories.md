# Runners W3: model/view split for the factories

## Issue

#502, wave 3 of the graph runners project (#492): CursorCloudFactory and CursorRemoteFactory front-ends get node models. Goal: a factory's follow-up (issue linking, `Closes #N`, the completion) never depends on a view existing; root cause of #458. Pattern from #498–#501 (`samdesk_ui.hosted_model`, `CanvasCopy`, runner.md "Recipe" and "Hosting a model in the canvas until the cutover").

## Finding: where the follow-up lives

The front-ends never did any follow-up. `link_pr_to_issue`, the `CLOUDSETTLED` / `CLOUDFINISHED` records and the VM cancel all run in the back-ends (`CloudFactoryManager`, `CloudRemoteManager`). #458 happened because the canvas's graph switch sent `KILLREQUEST` for the outgoing graph's back-ends mid-run. So the fix has two halves: the model declares the back-end (a runner `ensure`s it, and back-ends follow the running set, not the view), and the graph switch no longer kills a running graph's back-ends. The back-ends are untouched.

## Change

- **`samdesk_contracts.runner.factory`** (new): `FactoryModel(CanvasCopy, NodeModel)`, the shared board logic moved from `cloud_factory_frontend/app.py`: the `WORK` / `CLOUDRUN` (or `REMOTERUN`) / `CLOUDSETTLED` / `CLOUDFINISHED` reads, the queued / running / completed split, dismiss, depth, `_cancel` (one `CLOUDFINISHED` entry). Also `OrderRow`, `LiveRow`, `lamp_tip`. In contracts (like `BoardModel`) because a runner imports one node's directory at a time, so the remote model cannot import the cloud node's module.
- **Models** `cloud_factory_model.CursorCloudFactoryModel` and `cloud_remote_model.CursorRemoteFactoryModel` (remote: machine list, the `CLOUDQUEUE` order, `MACHINE` + `CLOUDTARGET`, `get_completed_order_status`, id-only lists, `abort_cloud_agent(order_id)`). View inputs: `set_max_depth`, and `choose_remote` (the dropdown; keeps a name off the list and keeps the choice when the write fails, as the old combo did). `backends` = the node name; remote `backend_parameter_names = ("MACHINE",)`, sent only when set (what `FeSpec.backend_parameters` sent). `FeSpec` now reads these declarations. Not `address_sink`.
- **The poll.** On a runner: a `call_later` timer every `POLL_INTERVAL_SEC`, the reads on a worker (`submit`), applied on the loop. The canvas copy sets `auto_poll = False`, `blocking_io = True`, and its view's `_poll` calls `poll_now()` on the frame thread at the old cadence: identical to before, so the canvas tests that call `board._poll(force=True)` and assert at once still pass. Writes (abort, remove, machine) are one `XADD` / `HSET` on the caller's thread, then a poll.
- **Views** are `ModelView`s. Older names (`_orders`, `_live`, `_completed`, `_dismissed`, `_redis`, `redis_url`, `_max_depth`, `_link_down`, `_has_error`, `_machine`, `_machines`) are properties onto the model; the row getters return the model's own lists, so `inst._orders.append(...)` (test_max_depth) still lands. Selection, `_last_poll`, lamps and blink stay in the view. `io` is the view module, so `POLL_INTERVAL_SEC` / `redis_connect` patched there still apply.
- **Entry modules**: `get_model_spec()`, view loaded lazily; `cloud_remote_node` forwards `preview_fixtures` and old view names through `__getattr__`. `<node>_model` in `py-modules`. `ACTIONS`, `API.md`, `test_action_parity`, wire contracts and graph JSON unchanged.
- **Canvas**: `DisplayEngine.load_graph` skips `KILLREQUEST` for the outgoing graph's back-ends when that graph is in `RUNNER:GRAPHS` (`_runner_owns_open_graph`; unreadable Redis or no name = not owned = old rules).
- Docs: runner.md (module table, status, double hosting, new "Factories" section with the `LAUNCHREQUEST` / `ensure` coexistence), both node READMEs' Halves tables.

## Decisions

- **Passive canvas copy**: while the graph is in `RUNNER:GRAPHS`, abort, remove, `select_available_remote` and `choose_remote` return false and the poll does not re-assert `CLOUDTARGET` (the runner's copy re-asserts it every poll; two writers would flap). Reading and dismiss (local to the board) go on.
- **`LAUNCHREQUEST` + `ensure`**: no double launch, both go through `ExecutionEngine.ensure` (one process per `(endpoint, MEMBER_ID)`; first wins, the other adopts). Parameters are not compared; the remote back-end reads `CLOUDTARGET` live anyway.
- **Graph switch**: only for graphs in the running set. A graph outside it keeps the old keep / kill / relaunch rules, so for it a switch still stops a factory mid-run; putting the graph in the running set is the remedy.
- A model-internal machine change updates the `MACHINE` parameter but does not relaunch the back-end (the runner only re-`ensure`s on a design `set_parameters`).

## Tests

- New `tests/test_factory_models.py` (22): MODELS table contract, pins/actions parity, not a sink, `backends` / `backend_parameters()` equal `FeSpec` / `BeSpec` (4 cases), model specs load with no Dear PyGui, runner catalog; headless on `ModelHost` + fenced Redis: the board fills and keeps polling with no view, remove / abort / dismiss, remote queue order + machines + target re-asserted + select, Redis down, restore; passive model, probe, `HostedModel` with `RUNNER:GRAPHS` set then cleared; a real `GraphRunner` ensures both back-ends with the right parameters, leaves `WORK:<member_id>` with 0 subscribers, and serves `REMOVE_QUEUED_ORDER` over `RUNNER:ACTION`.
- New `tests/test_runner_owned_switch.py` (3): switch away from a running graph kills nothing; outside the running set and with an unreadable running set, the old kill.
- Existing tests unedited. Linux (`samdesk-canvas:local` copy, Xvfb, `redis:7-alpine` on 6390 on its own network): factory, runner, hosting, W3 model, composed-chain and node-layout files: 478 passed, twice (the second run after the last edit). Full `-m canvas`: 378 passed, 1 skipped, 3 failed in `test_issue_selector_modes`, which fail the same way (7 of 14) on `origin/dev` in that container. Full `-m "not canvas"` (before the last two model tests were added): 1364 passed, 5 failed (`test_supervisor_resilience` ×4, `test_supervisor_runners` ×1: process-tree kills under a `sleep` PID 1), same on `origin/dev`.

## Open

- Until wave 4 nothing sends `RUNNER:ACTION`, so on a graph in the running set the canvas and MCP get false from abort / remove (the runner's copy would serve them). Same trade as the boards' passive press.
- The canvas copy still reads Redis on the frame thread (`docs/bugs/blocking_io_on_the_ui_thread.md`), unchanged; the runner's copy does not.
- Deleting a factory node from a running graph in the canvas still `KILLREQUEST`s its back-end (a design edit the runner does not see until wave 4 design commands).
