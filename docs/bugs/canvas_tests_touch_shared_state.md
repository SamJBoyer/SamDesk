Status (2026-11-13): fixed for the described cases. `SAMDESK_GRAPHS_ROOT` is read by `graphs_dir()` (`source/canvas/engine/graph_model.py:45-58`) and set by the `harness` fixture (`tests/conftest.py:287`); harness shutdown uses `GraphModel.close_all` (`harness.py:331-344`); the autouse Redis fence is in `tests/conftest.py`. A fence widening is being made now; re-check after it lands.

# Canvas tests no longer write shared Graphs/ or live Redis (fixed)

Previously: harness shutdown emptied tracked graph files via `delete_node` →
`save`, `remember_last_graph` repointed worktree `Graphs/CURRENT`, and
`redis_client` / default `REDIS_URL` flushed compose Redis on `6379`.

## Fix that landed

- `SAMDESK_GRAPHS_ROOT` — `graphs_dir()` / pointer / listing / boot helpers
  honor it at call time. The `harness` fixture sets it to a tmp `Graphs/`
  (same idea as `SAMDESK_LOGS_ROOT`). Unset → existing `GRAPHS_DIR`
  monkeypatches still work.
- `CanvasHarness.clear_board` / shutdown use `GraphModel.close_all()` (FE
  teardown, no save) so an emptied members map is not persisted.
- Autouse fixture fences `REDIS_URL` to `redis://127.0.0.1:6390/0`.
  `redis_client` opts back into the pre-fence operator URL and may flush
  that DB only; modules keep reading via `resolve_redis_url()` at call time.
- The graph bar labels and the browse dialog follow `graphs_dir()` too.
  Comparing against the `GRAPHS_DIR` constant turned every fenced file into
  a full path and opened the repo `Graphs/` folder from the `…` button.
