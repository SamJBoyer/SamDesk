# Vision Board

A pannable, zoomable sticky-note board with containers. It connects to nothing. See `API.md` for the gestures.

## No model, by decision

VisionBoard has no node model (#503). It has no pins, no actions and no logic that runs while a graph runs, so a graph runner has nothing to host: it reports the member `no_model` and keeps its parameters as given.

- **Persisted state is two graph parameters**, `NOTES` and `CONTAINERS` (JSON lists; coordinates in world units). They are what a design edit is, so they persist through the runner's design commands (`set_parameters`), not through model state (state is not saved in the graph file, and a drag would cost an action request per mouse move).
- **View-local state** stays in the view: the camera (pan, zoom), a drag in progress, the open text editor, the armed frame button.
- **On the operator canvas** (a viewer of the graph's runner, #504) the board sends `set_parameters` with the new `NOTES` / `CONTAINERS` when a sticky is placed, a drag is released, an edit ends, or a container is drawn, and only when they changed (a pan is the camera and sends nothing). The runner writes them into the graph file. In a preview, or on the test harness's legacy local board, nothing is sent and Capture reads the board through `read_parameters`.
- `board.py` (geometry, `load_board` / `dump_board`) imports no Dear PyGui; `app.py` draws it. The entry module `vision_board_node.py` loads `app.py` lazily, so a runner importing it does not load Dear PyGui.

The decision is recorded in `source/contracts/redis/runner.md` ("IssueBuilder and VisionBoard").
