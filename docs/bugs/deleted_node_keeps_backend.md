Status (2026-11-13): fixed. Verified by reading: `DisplayEngine.delete_selected` (`source/canvas/engine/display_engine.py:225-283`) queues KILLREQUEST for `outgoing - staying` endpoints, logs `Deleted node ... member_id=...`, and calls `_notify_graph_changed`. `tests/test_graph_switch_backends.py` covers it (`test_delete_selected_kills_the_backend_and_records_the_graph`, `test_delete_selected_keeps_a_backend_another_member_still_lists`). Caveat: the kill is per endpoint, not per member; see `one_backend_per_endpoint_serves_one_member.md`.

# Deleting a node leaves its backend running

Found 2026-10-10 in session `2026-10-10T18-20-30Z`. The canvas opened
`default.json` and launched `cloud_factory`. The operator deleted it, added
`cloud_remote`, and saved the board as `game.json`. `supervisor.md` has no
KILLREQUEST, and `cloud_factory` is still listening on its old `WORK:` stream.

`DisplayEngine.delete_selected` (`canvas/engine/display_engine.py`)
drops the member, its cables, and the hosted node. It never calls
`_kill_running_backends`, which only `load_graph` and `delete_graph` use. The
close-button path PR 260 replaced did not kill backends either, so this is
older than the Delete key.

The delete also writes nothing to `canvas.md`, and since PR 260 it no longer
publishes `CANVAS:GRAPH` (`_notify_graph_changed`) the way the close button
did. No test covers `delete_selected`.
