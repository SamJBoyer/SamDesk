# Minimap white speck

## Issue

The minimap always showed a tiny light-gray blot, about `(161, 163, 167)`. It is `graph_ref_node`, the empty probe used to map a screen point into editor-grid space. Dear PyGui still submits that node. ImNodes strokes every minimap node with `MiniMapNodeOutline` (default `200, 200, 200, 100`) at 1px, and that stroke is not scaled with the minimap. The probe title is empty, so the rect is zero-width and the stroke rasterizes as a speck.

## Change

`DisplayEngine._sync_ref_node` hides the probe while another shown node can anchor screen↔grid, and shows it again when the board is empty. `sync_members` calls it before each render. `host_all_members` calls it after seating a graph.

## Notes

Hidden probe rects go stale across pan, which is why `_grid_sample` ignores them. Do not leave the probe shown beside real nodes. Do not park it far off the origin; that stretches the minimap bounds. An empty board still uses the probe for drop and wheel zoom, and that case does not draw the speck.
