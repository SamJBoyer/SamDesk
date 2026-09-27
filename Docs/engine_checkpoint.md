# MegaDesk Engine — working checkpoint

Hand-off notes for the engine refactor. Delete this file once the work is merged.

## Goal (from the operator)

Make the **MegaDesk Engine** the base of the program. Everything visible becomes a
**panel** the engine hosts in one of five slots:

| Slot | Panel | Was |
| --- | --- | --- |
| top | file explorer (graph bar: pick / save / save-as / capture / delete) | `engine/graph_bar.py` |
| left | catalog | `DisplayEngine.build_sidebar` |
| center | canvas (node editor) | `DisplayEngine` + `main.build_canvas` |
| right | supervisor | `supervisor/panel.py` |
| bottom | status strip + keymap | `main.build_canvas` + graph bar status |

The engine owns: DPG context / viewport / menu bar / dock layout, the frame loop
(frame ticks, `frame_pump` drainage, local pub/sub drainage, display follow),
Supervisor startup (DEV_FLUSH_MODE flush, `ensure_supervisor_running`, canvas.md log
attach), and panel identity (panel id = pub/sub owner).

In-process FE ↔ FE / panel ↔ panel messaging: a Redis-shaped local pub/sub
(`channel` + field dict), delivered on the UI thread when the engine drains it
once per frame. Redis stays the FE ↔ BE transport.

Out of scope for this step (operator tabled them): engine-level connections /
cables, multiple canvases or center tabs.

## Decisions

- New top-level `MegaDesk-Engine/megadesk_engine/` (generic; never imports the
  canvas). `import_path_entries()` adds it so the baked container entrypoint picks
  it up without an image rebuild.
- Contracts gain `pubsub.py` (LocalPubSub, current/bind, engine channels),
  `panel.py` (Panel base, slot names, PanelHost protocol), `hit_test.py`
  (pointer-in-rect helpers shared by engine and canvas). `frame_pump` gains
  engine-driven mode (`claim()` / `tick()`); self-arming stays for contexts with no
  engine (node_harness, test_frame_pump).
- `MegaDesk-Canvas/main.py` stays the process entry (image entrypoint, healthcheck,
  `resolve_canvas_root` all depend on it) and is the composition root:
  `default_panels()` + `build_canvas()` → booted `Engine`; `main()` → `engine.run()`.
- `python -m supervisor` stays in `MegaDesk-Canvas/supervisor/` (canvas root drives
  worktree / metrics resolution). The engine owns *starting* it.
- `engine/display.py` (viewport size, fill display, chrome heights) moves to
  `megadesk_engine/display.py`.
- Engine channels (all string values, Redis-portable): `ENGINE:STATUS`
  (text, tone), `CANVAS:SELECTED` (member_id, name, backends), `CANVAS:GRAPH`
  (path, members, connections).
- DPG tags: panel root tags unchanged (`graph_bar`, `catalog_sidebar`,
  `graph_editor_host`, `supervisor_panel_window`, `bottom_bar`). Engine-owned:
  `engine_window` (was `graph_window`), `engine_row` (was `canvas_body`).
  Status text: `bottom_bar::status` (was `graph_bar::status`).
- Test harness: `harness.engine` = MegaDesk Engine, `harness.board` =
  DisplayEngine (was `harness.engine`). `pump(n)` = `engine.step()` n times.
- `main()` calls `engine.start_services()` before `model.load()` so graph-load
  errors land in canvas.md; `boot()` skips services already started.
- `CanvasPanel(save_on_shutdown=False)` by default; only `main()` saves on exit,
  so the harness never rewrites a test graph.
- Supervisor Logs-tab focus re-asserts on the frame after the request (ImGui
  shows a selected tab one render late; `on_frame` now runs before render).

## Baseline (before any change)

`pytest --ignore=tests/test_redis_provision.py` in `megadesk-test-runner`:
493 passed, 8 failed, 1 skipped. All 8 plus the redis_provision collection error
are pre-existing, filed in `Docs/Bugs/stale_model_and_pr_manager_tests.md`.

Run: `docker exec megadesk-test-runner bash -lc "cd /workspace && xvfb-run -a -s '-screen 0 1920x1080x24' /opt/megadesk/bin/python -m pytest -q -p no:cacheprovider --ignore=tests/test_redis_provision.py"`

## Progress

- [x] contracts: pubsub, panel, hit_test, frame_pump driven mode, import path
- [x] engine package: Engine, dock, display, services
- [x] canvas panels: canvas, catalog, file explorer, status, supervisor
- [x] main.py composition root + harness
- [x] tests migrated + new engine/pubsub tests
- [x] docs (ROBOTS, node_protocol, integration_testing, canvas.md, readme, visual-qa skill)
- [x] full suite vs baseline: 522 passed, same 8 pre-existing failures, 1 skipped
- [x] live container restarted: engine boots, graph + cables seated, Supervisor up,
  X11 preview aligned and full-bleed

Nothing is committed yet.
