# Selection outline stays on the node and off the panels

Task note, not a function card.

**Issue.** The signal outline was a viewport drawlist of the previous frame's content box. A node sitting under a side panel still drew that outline on the panel, and while the node was dragged the outline lagged the border ImNodes was drawing.

**Change.** The outline uses the ImNodes border committed for the coming frame, and strokes that leave the board are clipped to it. The clip does not add a line along the panel edge.

- module: engine.display_engine.DisplayEngine
- signature: _draw_selection_rings() -> None
- when: Every frame, after member positions sync. A selected hosted node gets a signal rectangle just outside the border ImNodes will draw. The rectangle is omitted where it would cover a panel.
