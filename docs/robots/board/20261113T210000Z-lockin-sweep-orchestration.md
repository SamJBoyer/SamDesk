# Lock-in sweep (bug sweep + test audit before the restructure)

## What happened

Before the planned structural refactor, a bug sweep and test audit ran across
the whole repo, followed by fixes in disjoint file sets. The fixers' own cards
cover the details:

- `20261113T202008Z-test-infra-lockin.md` — root `pytest.ini`, widened Redis
  fence, `redis` auto-mark, `redis_down` fixture, `pytest<9.2` pin.
- `20261113T201800Z-test-suite-stale-cleanup.md` — stale/vacuous tests, new
  `test_legacy_aliases.py`, `test_tracked_graphs.py`,
  `test_test_dispatcher_flow.py`.
- `20261113T204000Z-canvas-lockin-fixes.md` — graph load/save safety, unknown
  members preserved in the file, BEs kept across a graph switch, relative
  `graphs/CURRENT`.
- `20261113T203500Z-dispatch-lockin-fixes.md` — `WorkUndelivered`, claim
  expiry, CLOUDQUEUE-only recovery, cancel retry, `fixes_pr`, SDK timeouts.
- `20261113T202000Z-contracts-server-lockin-fixes.md` — compose network split,
  server hardening, trace redaction, `OP_*` scoping, installer exit codes.
- `20261113T202716Z-deferred-bug-notes.md` — what was deliberately left for the
  refactor, as notes in `docs/bugs/`.

## Done directly in this pass

- The tracked graphs folder was `Graphs/` while every code path uses lowercase
  `graphs` (`graph_model.GRAPHS_DIR`, `entrypoint.py`, `.gitignore`'s
  `graphs/CURRENT`). It only worked on case-insensitive filesystems (Windows,
  Docker Desktop bind mounts). Renamed to `graphs/` with a two-step `git mv`.
- Removed empty untracked leftovers that held only `__pycache__`:
  `source/nodes/{CloudFactory,CloudRemote,Git,GitIssueBuilder,MergeManager,WorkDispatcher}`
  and `source/SamDesk-{Canvas,Contracts,Engine}`.
- `test_canvas_lockin.py`: the "foreign CURRENT path" case used
  `/workspace/graphs/game.json`, which exists inside a container that mounts the
  checkout at `/workspace`. Swapped for a path that cannot exist.

## Verified state

Windows host, `-m "not canvas"` with a throwaway Redis on 6390: 895 passed,
1 skipped (symlink privilege). With Redis down: 0 failures, Redis tests skip.
Linux container from `samdesk-canvas:local` under Xvfb, full suite: 1113 passed,
1 skipped, 1 failed (the `/workspace` case above, since fixed).

Canvas tests on the Windows host are not the supported path: selection,
`test_modules::test_make_module...`, three `test_node_layout` zoom cases, and
`test_cloud_factory_scale` fail there but pass under Xvfb
(`docs/bugs/imnodes_selection_symbols_are_linux_only.md`).

## Follow-ups

- `docs/robots/ROBOTS.md` needs a synthesis pass: PRManager is still listed,
  the Tests section names `tests/pytest.ini` and the old fence, and the cards
  above change graph, BE, and dispatch behavior.
- Compose and `server.py` changes take effect only on the next `up.py`.
