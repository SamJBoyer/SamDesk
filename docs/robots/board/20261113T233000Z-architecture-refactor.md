# Architecture refactor (phases 1–7 of the 21:30 proposal card)

Done on `dev` as six local commits (not pushed): 75dc2fa, 9824cf3, 95937a7,
c088ecb, 66219e2, plus the phase 7 commit that adds this card. Baseline
before the work: 13 failing tests on Windows (3 ImNodes selection tests, 1
module test, and 9 `test_node_layout` cases where the board nodes' status row
is 1px over 2x at zoom 2.0). The same 13 fail after; nothing new.

## What changed and where it lives now

**Frame thread (phase 1).** `Engine` sets `manual_callback_management=True`,
and `Engine.run_callbacks()` runs DPG's queued callbacks at the top of every
`step()`. Every widget, handler, and frame callback now runs on the frame
thread. Blocking work goes through `samdesk_contracts.offload.submit(fn,
on_done=, on_error=)`: `fn` runs on a pool of 4 workers, and the callbacks run
on the frame thread in `frame_pump.tick()`. `frame_pump.reset()` bumps
offload's generation, so a result from a destroyed context is dropped.
`redis_connect` defaults its timeouts (2 s connect, 5 s read, 30 s health
check); pass `socket_timeout=None` for a reader that blocks longer.
`CableGraph._sinks_snapshot` is what `addressed_sinks` returns off the frame
thread.

**Package layout (phases 2 and 3).** Each `source/<part>/` holds one package:

- `contracts/samdesk_contracts`: no Dear PyGui, imports no other samdesk package
- `ui/samdesk_ui`: layout, cables (including `dispatch_to_connected_sinks`), frame_pump, zoom, hit_test, scroll_box, panel, node_select, board
- `engine/samdesk_engine`
- `supervisor/samdesk_supervisor`: `python -m samdesk_supervisor`, headless
- `canvas/samdesk_canvas`: `main`, `__main__` (`python -m samdesk_canvas`), `board/` (was `canvas/engine`), `panels/` (including `supervisor.py`, the Supervisor panel), `testing/` (was `samdesk_contracts.testing`)

`tests/test_package_boundaries.py` enforces who may import whom. The scan also
catches imports inside functions. `resolve_source_root()` reads
`SAMDESK_SOURCE_ROOT` or its own `__file__`, never the working directory.
`SAMDESK_CANVAS_ROOT` and `resolve_canvas_root` are gone, and
`core_package_dirs()` lists the import roots. The container runs `python -m
samdesk_canvas` with cwd `source/`, and the compose healthcheck greps for
`samdesk_canvas`.

**Board nodes (phase 4).** `samdesk_ui.board.PollBoard` holds the shared
skeleton of TicketDispatcher, MergeResolver, and TestDispatcher. Subclasses set
`NODE`, `WELL`, `ROW_GROUP`, `ROW_BUTTON`, and `live`, and implement
`build_ui`, `_fetch_once`, `_drain_ui_queue`, and `_label_row`. Rows are
`self._rows` on all three; TicketDispatcher's `_tickets` is gone. A test that
fakes the GH cable patches `samdesk_ui.board.connected_gh_url`.

**Claims (phase 5).** `samdesk_contracts.wire.claims.issue_claims(client,
owner, repo, session_orders, *, handoff_holds=True)` plus `SessionOrders`.
TicketDispatcher uses the defaults. MergeResolver passes
`handoff_holds=False` and rebuilds `_stale` (fixing) and `_failed` on every
poll.

**Back-ends (phase 6).** One BE per graph member. The Supervisor's singleton
key is `(node_endpoint, MEMBER_ID)`. The canvas uses `BackendKey =
tuple[str, str]` throughout launch, keep, and kill. The proposal card said one
BE per type; that was dropped because CursorRemoteFactory's manager is
per-sink throughout.

**Phase 7.** `.github/workflows/tests.yml` runs a headless job and a canvas job
on Xvfb, with Redis on 6390. It has not run on GitHub yet. Stale `metrics/`
docstrings now say `output/`. Status lines were added to the bug notes this
work resolved.

## Verified

- Full suite after every phase (1,123 passed at the end, same 13 baseline failures).
- `tools/scripts/up.py` rebuilt the image. The canvas container went healthy, the Supervisor launched both factory BEs with their member ids, 14 saved cables were seated, and the board rendered at http://127.0.0.1:8082. The stack was shut down again afterwards.

## Not done / next

- `tests/` still sits in one flat folder. Moving it into per-package folders conflicts with `from conftest import …` and the flat `sys.path` setup, so it was left alone.
- The CI canvas job's apt packages are a best guess until it runs.
- `Engine.start_services()` still blocks on Supervisor start before the first frame.
- TestDispatcher keeps its own `InHand` claim logic, keyed by (pull, skill). It could move onto `wire.claims` with a skill filter.
- Human-owned docs still say `source/Nodes/` and the old canvas paths (`AGENTS.md`, `README.md`). `docs/robots/ROBOTS.md` needs a synthesis pass for the new package names.
- The root `metrics/` folder is an untracked leftover from older log paths. Nothing writes to it any more. It was not deleted.
