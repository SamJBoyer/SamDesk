# Canvas tests write to shared state the harness does not isolate

Found 2026-09-17 while running `tests/test_agent_node.py` on a Windows host that
also had the compose stack (`megadesk-canvas`, `megadesk-redis`) up.

## Symptoms

1. `Graphs/crew.json` was silently emptied by a test run. `harness.load_graph`
   opened the repo file, and `CanvasHarness.shutdown()` → `clear_board()` →
   `GraphModel.delete_node()` calls `self.save()` per member, so teardown wrote
   an empty `members` map back to the tracked graph.
2. `Graphs/CURRENT` was repointed to whatever the last test opened.
   `DisplayEngine.load_graph` calls `remember_last_graph`, and the harness
   fixture only isolates `Logs/` (`MEGADESK_LOGS_ROOT`), not `Graphs/`.
3. `REDIS_URL` defaults to `redis://127.0.0.1:6379/0`, which is the live compose
   Redis. The `redis_client` fixture `flushdb()`s it around every test, and any
   harness drop of a node with `FeSpec.backends` would `XADD` a real
   `SUPERVISOR:LAUNCHREQUEST` to the container's Supervisor.
   `Docs/integration_testing.md` says not to do this, but nothing enforces it.

## Why it matters

Two agents (or one agent and one human) running canvas tests on the same host
corrupt each other: tracked graph files get rewritten, the operator's last-open
pointer moves, and the live Supervisor loses its singleton / heartbeat / running
node hashes mid-run.

## Workaround in use

- Tests copy repo graphs to `tmp_path` before `load_graph` (see
  `test_crew_graph_seats_a_legible_board`), and a test asserts `Graphs/CURRENT`
  is untouched by opening a graph in the harness.
- Run the suite with `REDIS_URL` pointed at an unreachable port
  (`redis://127.0.0.1:6390/0`) unless a test genuinely needs Redis.
- One canvas process at a time on a host; never run canvas tests concurrently.

## Suggested fix

- Give `GRAPHS_DIR` / `last_graph_pointer_path()` an env override
  (`MEGADESK_GRAPHS_ROOT`) and have the `harness` fixture set it to `tmp_path`,
  matching `MEGADESK_LOGS_ROOT`.
- Have the `harness` fixture fence `REDIS_URL` to an unreachable URL by default
  and let Redis-needing tests opt in through `redis_client`.
- Consider making `clear_board()` call `close_all()` (which does not save)
  instead of `delete_node()` per member.
