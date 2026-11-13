# Deferred bug notes for the structural refactor

## Issue

A read-only sweep found defects. The small ones were fixed by other agents. The ones that belong to the structural refactor were deferred, and needed to be written down so the refactor addresses them. The existing notes in `docs/bugs/` also had no status.

## Change

Docs only. Each claim was checked against the code before it was written.

New notes in `docs/bugs/`:

- `dpg_callbacks_race_the_frame_thread.md`: DPG callbacks and the WorkStage/Switch listener threads race `Engine.step` (no `manual_callback_management`).
- `blocking_io_on_the_ui_thread.md`: Redis polls without socket timeouts, whole-file log tail, `start be` up to 12 s, `xdpyinfo` every 0.5 s on the frame thread.
- `one_backend_per_endpoint_serves_one_member.md`: one BE per endpoint gets only the first member's `MEMBER_ID`; delete and re-add in the kill window leaves no BE.
- `supervisor_singleton_and_shutdown_robustness.md`: lock taken before ALIVE and unconditional ALIVE delete, no process group on Linux, `NODE:SHUTDOWN:<uuid>` never expires.
- `trace_sync_stalls_on_one_unwritable_entry.md`: one unwritable entry blocks all trace filing.
- `imnodes_selection_symbols_are_linux_only.md`: Linux-mangled ImNodes symbols, plus the three canvas tests that fail on Windows.
- `merge_resolver_fixing_state_is_memory_only.md`: "fixing" is an in-memory set, so it sticks after a failed agent and is lost on restart.
- `cloud_factory_launch_and_poll_edge_cases.md`: failed `send` can orphan an agent, and the Remote machine refresh stalls `poll_once`.
- `contracts_and_security_leftovers.md`: Redis URL helpers (IPv6, unix), `ensure_clone` allowlist and `--`, Selkies auth, Redis auth, `REDIS_URL` in logs.
- `test_suite_structure.md`: CI coverage, the canvas image lacks pytest, duplicated tests, and gaps.

A status line was added at the top of each existing note (the bodies are unchanged): `deleted_node_keeps_backend` (fixed), `stale_node_paths_after_flatten` (outdated, other stale paths remain), `redis_test_fixture_flushes_live_redis` and `canvas_tests_touch_shared_state` (fixed, fence widening in progress), `session_log_one_token_per_line` (resolved), `selkies_black_screen_pixelflux` (fixed in tree), `worktree_root_follows_installed_supervisor` (still open), `vertical_node_gap_wobbles_on_zoom` (fixed in tree, contrary to the "still open" report), `canvas_context_recreate_segfault` (mitigated, upstream), `caption_cut_button_does_not_zoom` (resolved), `node_ui_layout_quality` (implemented).

## Notes

- Claims that were corrected or left out: the Remote factory "two nodes share a sink id and overwrite `CLOUDTARGET`" was not written (sink ids are per-member UUIDs); "8 near-identical `fake_urlopen`" is 7; `test_cloudfactory_flow.py` and `test_cloudremote_flow.py` only partly mirror each other and use no `parametrize`; the ~40 s Remote machine stall is the worst case, not the common one.
- Line numbers are as of this card. `display_engine.py`, `runtime.py`, `manager.py`, and `tests/conftest.py` were being edited by other agents while the notes were written.
- The Windows-only selection failure was confirmed by probing the `.pyd` for the symbols, not by running the three tests.
