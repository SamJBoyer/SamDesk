# Runners W2: graph runner process

## Issue

#496, wave 2 of the graph runners project (#492). `python -m samdesk_runtime.runner --graph <name>`: the process the Supervisor (#497, already merged) spawns for each running graph. It runs the graph's node models on the W1 runtime core with no canvas and speaks `source/contracts/redis/runner.md`.

## Change

New package `source/runtime/samdesk_runtime/runner/`:

- `process.main`: the command line. Needs `SAMDESK_RUNNER_ID` (never makes one up) and `--graph`; refuses a mismatched `SAMDESK_GRAPH`. Loads `$SAMDESK_GRAPHS_ROOT/<name>.json` (default `<checkout>/graphs`), `apply_import_path()`, `configure_node_logging`, SIGTERM/SIGINT → exit 1.
- `graph_runner.GraphRunner`: groups at `$` first, heartbeat, load (shared validation), build members through the catalog (`no_model` / `error` reported, never fatal), restore state from a crashed runner's `RUNNER:MEMBER` hash when `node_name` matches, seat cables (legacy pin names and kinds), drop stale member hashes, start, publish `RUNNER:STATE` / member hashes (coalesced per member to 100 ms, latest wins) / `RUNNER:EVENTS` (status, design, member, when, error), `ensure` back-ends, serve control / design / action. Design commands apply live, bump `rev`, emit `design`, and write the file atomically. Reload re-imports models, rebuilds, reseats, re-`ensure`s, and replies after the ensures (at most 7 s).
- `catalog.ModelCatalog`: node name → model class, importing only the nodes the graph uses; `reload()` re-imports the model module then the entry module.
- `liveness.Liveness`: heartbeat thread with its own client (5 s, `EXPIRE 15`, first beat at once, immediate beat on status change); exits on Redis down 20 s (code 3) or `SUPERVISOR:ALIVE` absent 20 s (code 4). `halt()` under the beat lock so a clean stop's key deletion cannot be undone by a late beat.

Shared, pure graph loading: `samdesk_contracts.graph_file` (`read_graph_document`, `parse_graph_document`, `GraphError`, `GraphDocument`, `read_connection(s)`, `check_member_shape`, `atomic_write_json`, `write_graph_document`, `TYPE_DISCRIMINATOR`, `LEGACY_PIN_NAMES`, `seat_pin_name`). `samdesk_canvas.board.graph_model` re-exports the old names (`_read_connection`, `_atomic_write_json`, …), `samdesk_member.TYPE_DISCRIMINATOR` and `cables._SEAT_ON` now come from it. Canvas behaviour unchanged (same messages, same rewrite; the legacy-kind rewrite now reads `LEGACY_KINDS`).

Discovery: `samdesk_contracts.discovery` gains `model_spec_of(module)`, `node_module(name)` (imports one node only), `load_model_spec(name)`, `discover_models()` (the last two exported from `samdesk_contracts`). `SAMDESK_NODES_ROOT` points discovery at fixture nodes in tests.

`ModelHost.set_raw_parameters(member_id, values)`: graph strings for a `no_model` / `error` member (W1's `set_parameters` still refuses those with `not_running`).

`runner.md`: status line; new "The runner process" section (start order, threads, exit codes); "Recipe: giving a node a model (wave 3)" under Node model; small clarifications (reload reply waits for ensures, no `ensure` for `no_model`, serial back-end worker, raw parameters for `no_model`, `changed: false` leaves `rev` and the file alone except `save`, a failed write still leaves the change live, legacy pin seating, kept-aside members and cables). No wire field changed.

## Decisions

- A back-end-only node is a model with only declarations (`backends`, `backend_parameter_names`, `state() -> {}`); its launch parameters come from the graph file through `ctx.parameters`. A `no_model` member sends no `ensure`: the canvas still launches today's back-ends until each node is migrated (wave 3), and the runner would otherwise have to import FE specs.
- Back-end requests go through one serial worker so `release` then `ensure` (a back-end parameter change, or remove then re-add) reach the Supervisor in order.
- Members whose id the protocol refuses, and cables that cannot be seated, stay in the file unchanged (as the canvas keeps a missing node's record). Cables cut by a reload move there and are retried on the next reload.
- When an end is seated on a replacement pin, the cable takes the declared pin's kind (`why` → `work_order`).
- `rev` starts at 0 for every runner process, as runner.md says, even after a crash restart.
- A graph file that cannot load: `error` event, exit 2 (the Supervisor's restart policy then marks it `failed`).

## Tests

`tests/test_graph_runner.py` (14) with fixture nodes in `tests/runner_nodes/` (`RunnerTestCounter`, `RunnerTestWorker` back-end-only with a real `BeSpec`, `RunnerTestNoModel`): shared validation identity; catalog; headless run (heartbeat, STATE, legacy cables seated, no_model, ensure parameters, WHEN cascade, logic tick); actions and every error code, bad version, expired; design add / connect / set_parameters / raw parameters / place / disconnect / remove / save, all persisted; back-end release-then-ensure ordering and refused ensure as an error event; control stop; reload; crash restore with node_name match; bad graph exits 2; no Supervisor exits 4; Redis down exits 3; the real module as a child process (crash → restore, reload re-imports an edited model module, stop exits 0 in under 5 s); the real Supervisor spawns the real runner (back-end launched with graph-file parameters, actions, reload keeps the back-end, design persists, crash → restart → restore, stop stops the back-end).

Windows host, repo `.venv`, throwaway Redis on 6394: `pytest tests/test_graph_runner.py` 14 passed; `tests/test_supervisor_runners.py tests/test_runtime.py tests/test_runner_contract.py tests/test_package_boundaries.py tests/test_discovery.py` 119 passed; canvas graph-loading files `test_graph_model test_canvas_lockin test_legacy_aliases test_tracked_graphs test_graph_switch_backends test_graph_bar test_modules test_cables test_mcp_server`: 192 passed, 3 failed and 5 errors, all known or environmental (`test_modules::test_make_module_saves_selection_and_drop_recreates_it` is a listed Windows failure; `test_mcp_server` needs `anyio`, not installed in this venv).

## Open

- Entry modules import their Dear PyGui `_app` modules, so a runner that calls `get_model_spec` imports Dear PyGui (no context is created). Wave 3 may make `get_fe_spec` import the view lazily.
- MCP's `_SEATS_ON` copy in `samdesk_engine.mcp.workspace` was left alone (MCP is out of scope).
- Reload does not release endpoints a re-imported model no longer declares.
