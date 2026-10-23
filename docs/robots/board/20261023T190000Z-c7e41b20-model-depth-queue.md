# model depth queue

Task note, not a function card.

**Issue.** The model node was three dropdowns (catalog, short list, model in use) plus a depth field. The short list did not behave as a depth queue, and scrolling the open catalog zoomed the canvas. That zoom had been removed for the graph bar only.

**Change.** The rightmost dropdown is gone. Left column: a search field, then the catalog. Right column: the depth incrementor (`max_depth`), then the depth queue. Picking a catalog row calls `SELECT_MODEL`. Clicking a queued row calls `USE_MODEL` and that string is what the MODEL pin broadcasts. The lamp on that row is lit. Search filters the dropdown; `LIST_MODELS` is still the full catalog.

The wheel bug came back because a combo list is an ImGui popup, not a child of the node. While it is open the combo's rect collapses to a zero-height line and the list hangs over the board. The canvas hit test walks the node tree, misses the popup, and zooms. The old fix measured only the graph bar combo (`FileExplorerPanel.blocks_pointer`). The model catalog is a new combo, so the same popup zoomed the canvas again.

`samdesk_contracts.scroll_box` is the shared scroll box. `layout.combo` and `layout.list_well` register with it. The canvas asks `claims_wheel` before it zooms, so the next combo or well does not have to grow its own popup math. The graph bar's small list still passes `max_rows=4` into the same helper.

**Behavior to know.** Default depth is still 2, limit 20. Raising it grows the well and keeps older models; lowering it drops the oldest. A blank drawlist (`queue_pad`) holds the unused rows. The chosen model is no longer its own dropdown. `docs/humans/HUMANS.md` and `docs/robots/ROBOTS.md` were not edited.
