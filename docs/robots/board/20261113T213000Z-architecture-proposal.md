# Architecture proposal (awaiting human approval)

Read-only survey of `source/` on `dev` (after f78b4f0). Nothing was changed in code.
Several bug notes in `docs/bugs/` say "deferred to the structural refactor". This card is
the proposed refactor, so those bugs and the code moves can happen once.

## Findings

- **Two threads touch Dear PyGui.** `Engine` never sets `manual_callback_management`, so widget
  callbacks race `Engine.step` (`dpg_callbacks_race_the_frame_thread.md`). Panels and nodes also
  do blocking I/O on the frame thread (`blocking_io_on_the_ui_thread.md`). Each board node rolls
  its own `_poll_loop` thread plus `_drain_ui_queue`.
- **`samdesk_contracts` is several packages in one.** It holds pure wire protocols, a 1055-line
  GitHub REST client (`human_gate.py`), 1Password and keychain code, the DPG layout kit, DPG pin
  helpers (`cables.py`), and a test harness that imports canvas internals
  (`testing/harness.py` → `engine.display_engine`). So every back-end process depends on
  `dearpygui`, and contracts depends on canvas (the wrong direction). `server.py` copies
  `json_cable.packet` because it cannot import contracts.
- **Generic top-level package names.** The canvas ships top-level packages named `engine`,
  `supervisor`, and `panels`, next to `samdesk_engine` and `supervisor/engine.py`. `paths.py` finds
  the checkout by importing `supervisor`, which picks up a stale editable install
  (`worktree_root_follows_installed_supervisor.md`). The Supervisor is a standalone process that
  outlives the Engine, but it lives under `canvas/`.
- **Board nodes repeat each other.** TicketDispatcher, MergeResolver, and TestDispatcher (~3,400
  lines) share the same skeleton: `_clamp_depth`, `_reserved_pad_height`, `_row_theme`,
  `_sync_url_from_connection`, `_poll_loop`, `_drain_ui_queue`, `_apply_layout`, `_hold_depth`,
  `_fit_row_widths`, `_apply_zoom`, `_add_tip`/`_set_tip`, `_fit`, and the same public calls.
- **"In hand" state has three implementations.** TicketDispatcher `_issue_claims`, TestDispatcher
  `InHand`, and MergeResolver keep fixing marks only in memory
  (`merge_resolver_fixing_state_is_memory_only.md`).
- **One back-end per endpoint serves one member** (`one_backend_per_endpoint_serves_one_member.md`).
  This needs a human decision on the BE-to-member model.
- **Imports depend on path setup.** `apply_import_path` + `PYTHONPATH` + about 10 `sys.path` edits.
- **Housekeeping.** Untracked `metrics/` at root, plus `metrics/` paths in docstrings (`trace.py`,
  `node_logging.py`, `graph_model.py`). `source/Nodes` vs `source/nodes` in human-owned docs. CI runs
  3 of 87 test files (`test_suite_structure.md`).

## Proposed phases (each one is a separate PR into `dev`)

1. **Single-threaded UI plus an engine worker pool.** Set `manual_callback_management=True` and call
   `dpg.run_callbacks` inside `Engine.step`. Add `engine.offload(fn, on_done)`, where `on_done` runs on
   the frame thread. Move the Supervisor panel poll and log tail and the node poll loops onto it.
   Fixes the two threading bugs.
2. **Split contracts by dependency.** `samdesk_contracts` (pure: specs, wire, parameters, secrets,
   paths, pubsub, supervisor_client, node_runtime, trace, json_cable), `samdesk_ui` (layout, chrome,
   pin helpers, frame_pump, hit_test, scroll_box, zoom, panel), `samdesk_github` (human_gate, repo),
   and `samdesk_host` (onepassword, secret_store). Move the testing harness to `tests/`. Add an
   import-rule test so the pure package never imports `dearpygui` or canvas code. Then `server.py`
   imports `json_cable` instead of copying it.
3. **Rename and relocate packages.** `canvas/engine` → `samdesk_canvas.board`, `canvas/panels` →
   `samdesk_canvas.panels`, and `canvas/supervisor` → `source/supervisor/` as `samdesk_supervisor`.
   `resolve_*_root` anchors on `__file__` and env vars only. Install with `pip install -e`, both in
   the venv and in the image (editable, so the bind-mount still edits live). Remove the `sys.path`
   edits.
4. **`PollBoard` base in `samdesk_ui.boards`.** Hooks: `fetch(url) -> rows`, `row_state`,
   `row_label`, `on_press`. The three board nodes keep their own packages, entry points, and public
   API. Only the shared skeleton moves.
5. **One claims module** (`samdesk_contracts.wire.claims`) that reads `CLOUDRUN` / `REMOTERUN` /
   `CLOUDQUEUE` / `CLOUDSETTLED`. All three boards use it. Fixes the MergeResolver memory-only bug.
6. **BE-to-member model.** Needs a decision. The recommendation is one BE per type that serves every
   member: the launch and kill packets add or remove a member id, and the manager subscribes to each
   `WORK:<member>`.
7. **Tests and CI.** Reorganize `tests/` to mirror the new packages. Add `tests.yml`
   (`-m "not canvas"`, plus a canvas job on Xvfb). Clean up `metrics/` and stale docstrings. File the
   human-doc path fixes as bugs.

## Notes for the next agent

- Do not start a phase until a human approves it. Phases 1, 2, and 4 each stand alone. Phase 3
  touches almost every import, so it should land when no other branch is open.
- Phase 4 must respect `docs/policies/node-style.md` (no new public API without asking).
