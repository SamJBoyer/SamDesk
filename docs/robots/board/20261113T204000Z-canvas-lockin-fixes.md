# canvas / engine / Supervisor lock-in fixes

## Issue

Before the structural refactor, a read-only sweep of `source/canvas/` and
`source/engine/` found 13 defects. Each was re-read in the code and fixed with a
small change and a regression test. No renames, no refactors.

## Behavior changes (read these first)

- **Unknown members stay in the file.** A member whose node is not installed
  (or whose `get_fe_spec` raises) is still not hosted on the board, but its
  record, and every cable that touches it, are kept on `GraphModel`
  (`opaque_members`, `opaque_connections`) and written back unchanged on save,
  in their original order. Before, the next save deleted them. A cable whose
  other end is not in the file at all is still dropped (and logged). Deleting a
  hosted member also drops the kept cables that touch it. ROBOTS.md still says
  "An uninstalled `node_name` is skipped, and cables to that member are
  dropped": skipping on the board stays, dropping from the file is gone.
  `GraphModel.add_module` (dropping a module) is unchanged: it still skips an
  uninstalled node and the cables to it, because a module drop makes fresh
  copies.
- **Back-ends stay up across a graph switch.** `DisplayEngine.load_graph` keeps
  a running BE when the incoming graph lists the same endpoint and would launch
  it with the same parameters, `MEMBER_ID` included (the BE listens on
  `WORK:<MEMBER_ID>`). The comparison is the running entry's `parameters` field
  against `{**backend_parameters, MEMBER_ID}` of the first member that lists the
  endpoint. Only the other outgoing BEs are killed, and only those are
  relaunched. If Redis or the Supervisor cannot be read, nothing is kept (the
  old kill + relaunch). In practice two different graphs rarely share a member
  id, so this mostly keeps a BE when the same graph is reopened or a graph and
  its copy are switched between.
- **`graphs/CURRENT` is relative.** `remember_last_graph` stores `game.json`
  when the file is inside the graphs home, and an absolute path otherwise.
  `read_last_graph_path` accepts a relative path (under the home, no `..`
  escape), an absolute path, or an absolute path from the other side of the
  container / host split whose basename exists in the home (`/workspace/...` and
  `C:\...` are both recognised on either OS). An unusable `CURRENT` is logged
  (`... is not usable (reason); opening default.json instead`).
- **A boot graph that fails to load is never saved over.** `main.load_boot_graph`
  logs the error and calls `GraphModel.block_saves`; `save()` then does nothing
  (with a warning) for that path, so neither the exit autosave nor a node drop
  onto the empty board rewrites it. Opening another graph (`load_from`) or Save
  As clears the block. `CURRENT` is not rewritten for that file.
- **A failed boot does not autosave.** `CanvasPanel` autosaves on shutdown only
  after `ready()` finished (members hosted, cables seated).
- **delete_graph swaps first.** The fallback is the first other graph that
  passes `is_graph_file` and loads. The file is deleted only after the swap
  succeeded. If valid candidates exist but none loads, nothing is deleted and
  `GraphError("<name> not deleted: ...")` is raised. With no valid candidate the
  old behavior stands: file deleted, board cleared, model keeps the path.

## What changed, by fix

1. Failed boot wipes cables: `panels/canvas.py` `_board_ready`.
2. Failed boot-load overwritten on exit, and silent CURRENT fallback:
   `main.py` `load_boot_graph`, `graph_model.py` `block_saves` / `saves_blocked`,
   logging in `read_last_graph_path`.
3. `Engine.step` wraps each panel `on_frame`; one `samdesk.engine` error per
   panel and exception type, the loop keeps running (`engine.py`).
4. Unknown members preserved (see above) in `graph_model.py` (`_build`,
   `_install`, `_write`).
5. Supervisor `kill()` on an untracked unique id, and `kill_all`'s Redis-only
   sweep, now call `request_shutdown` for that id before deleting the hash
   (`supervisor/engine.py`). A refused kill (endpoint mismatch) requests nothing.
6. `process_registry._shutdown_one` only runs `taskkill /F` while
   `proc.poll() is None` (Windows).
7. Graph switch keeps matching BEs (see above): `display_engine.py`
   `_backend_parameters`, `_backend_launches`, `_reusable_backends`.
8. `delete_graph` ordering (see above); `GraphModel.delete_file(path=None)` can
   now delete a given path.
9. `read_graph_document` rejects a bad `position` (missing/short/non-numeric/
   bool/NaN), non-object `data` or `parameters`, and non-numeric
   `data.width` / `data.height` with `GraphError`. `GraphModel.prepare(path)`
   reads, validates, and builds members with nothing mutated;
   `load_from(path, prepared=None)` installs only after that succeeded, so a
   refused file leaves the open graph, its path, and its board alone.
   `DisplayEngine.load_graph` calls `prepare` before it resets cables or kills
   BEs. A member that still cannot be built raises `GraphError`
   (`<file>: member <id> cannot be loaded (...)`).
10. CURRENT relative (see above).
11. `GraphModel.save_as` restores `path` when the write fails.
12. `CableGraph.forget_node` also clears `json_handlers` for that node.
13. `destroy_hosted_node` logs a failing FE cleanup (`samdesk.canvas`,
    `FE cleanup failed for <tag>; continuing teardown`) and keeps tearing down.
    The same swallow inside `SamDeskMember.open_on_graph`'s `_hosted_cleanup`
    (the closure that actually runs the FE's cleanup) now logs too, otherwise
    fix 13 would have been a no-op.

## Tests

- `tests/test_canvas_lockin.py` (new): shape validation, atomic `load_from`,
  CURRENT (relative, absolute, foreign, `..`, logged fallback), `save_as`
  failure, blocked boot graph (`load_boot_graph`), `CanvasPanel` autosave gate,
  a `canvas`-marked real boot whose later panel fails (file bytes and cables
  unchanged), FE cleanup logging.
- `tests/test_graph_model.py`: the old "drop cables to a skipped member" test now
  asserts the opposite (record and cables kept, dangling cable dropped, order
  preserved), plus deleting a member drops the kept cables on it.
- `tests/test_graph_switch_backends.py`: fake endpoint names replaced by
  `CursorCloudFactory` / `CursorRemoteFactory`; keep, relaunch (member id,
  parameters), drop, add, Supervisor-down cases; `delete_graph` fallback order and
  the refused-fallback case.
- `tests/test_engine.py`: a panel whose `on_frame` raises does not stop the loop
  (`canvas`).
- `tests/test_backend_singleton.py`: untracked kill, refused kill, `kill_all`
  sweep, no forced `taskkill` on an exited child.
- `tests/test_cables.py`: `forget_node` clears json and pulse handlers.

## For the next agent

- ROBOTS.md needs a synthesis pass: the "uninstalled `node_name`" sentence, the
  `CURRENT` description, "The BE for an endpoint is killed only when no remaining
  member lists that endpoint" (add the graph-switch keep rule), the Engine `step()`
  line (per-panel isolation), the Supervisor `kill` / `kill_all` lines, and the
  Tests section (`tests/test_canvas_lockin.py`).
- The container still writes `graphs/CURRENT` with whatever the older code wrote
  (absolute); the new reader handles it, and the next open rewrites it relative.
- A hosted node whose FE `build` fails still loses its cables on the next save,
  because `restore_connections` skips a cable with a missing pin and the live
  cable set is what `_store_connections` writes. Same class as fix 4, not fixed:
  it is the documented "Load drops cables whose ends are not seated" rule.
- `tests/test_modules.py::test_make_module_saves_selection_and_drop_recreates_it`
  fails on Windows before and after this change: it selects nodes with
  `select_in_rect`, the same ImNodes selection path as the three known Windows
  failures (`docs/bugs/imnodes_selection_symbols_are_linux_only.md`).
- On this Windows host a refused loopback TCP connect takes about 2 s, and the
  fenced `REDIS_URL` (port 6390) is refused, so canvas tests that poll Redis ran
  at roughly 14 s each while other agents were also running tests.
