# Deleting a node leaves its backend running

Found 2026-10-10 in session `2026-10-10T18-20-30Z`. The canvas opened
`default.json` and launched `cloud_factory`. The operator deleted it, added
`cloud_remote`, and saved the board as `game.json`. `supervisor.md` has no
KILLREQUEST, and `cloud_factory` is still listening on its old `WORK:` stream.

`DisplayEngine.delete_selected` (`SamDesk-Canvas/engine/display_engine.py`)
drops the member, its cables, and the hosted node. It never calls
`_kill_running_backends`, which only `load_graph` and `delete_graph` use. The
close-button path PR 260 replaced did not kill backends either, so this is
older than the Delete key.

The delete also writes nothing to `canvas.md`, and since PR 260 it no longer
publishes `CANVAS:GRAPH` (`_notify_graph_changed`) the way the close button
did. No test covers `delete_selected`.
