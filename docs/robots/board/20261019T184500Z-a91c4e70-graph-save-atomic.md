# graph-save-atomic

Task note, not a function card.

**Issue.** `GraphModel.save` opened the graph with `open(path, "w")` and `json.dump`ed into it. That truncates first, so a crash, a full disk, or a `TypeError` from an unserializable value left the open graph empty or cut off. Saves run on every member change. `save_module` had the same hole: `Path.write_text` truncates before the write finishes. `remember_last_graph` already used a temp file and `replace`.

`_populate` skipped a member whose `node_name` is not installed, then copied `document.connections` whole. Cables to that member stayed in the model. The next save wrote them back, and seating warned and skipped them on every later load.

**Change.** `_atomic_write_json` (engine/graph_model.py) writes the document to a sibling `*.tmp` and `replace`s the target. `GraphModel.save` and `save_module` both use it. A failed dump or a failed write deletes the temp file and leaves the previous file bytes untouched.

`_populate` keeps a cable only when both ends are members that were actually seated. Dropped cables are logged once (`dropped N cable(s)`). Load does not rewrite the file; the next save is what forgets them.

**Behavior to know.** A graph opened while a node is uninstalled still has the skipped member and its cables on disk until something saves. Reinstalling the node and reloading before that save brings the cables back.
