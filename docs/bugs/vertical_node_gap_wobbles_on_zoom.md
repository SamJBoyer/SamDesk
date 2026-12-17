Status (2026-11-13): fixed in tree, so the "Open." line below is stale. Commit `9c5ae74` floors vertical metrics (`floored_size` / `floor_style` in `source/contracts/samdesk_contracts/zoom.py`) and pads each hosted node to `round(H1 * zoom)` (`DisplayEngine._ensure_bottom_pad`, `_sync_height_pads`); the board card `docs/robots/board/20261111T195030Z-vertical-node-gap-zoom.md` describes it and `tests/test_vertical_gap_zoom.py` pins it. The table below was not re-measured, and the state of GitHub issue #385 was not checked.

# Vertical gap between stacked nodes wobbles on wheel zoom

Open. Found 2026-11-11. Tracked in https://github.com/SamJBoyer/SamDesk/issues/385.

Wheel zoom keeps side-by-side gaps proportional (within 1–2 px) but the gap under a tall node jumps around on every notch. Measured with `CanvasHarness`, PR Manager stacked 40 world px above Ticket Dispatcher:

| zoom | 2.14 | 1.95 | 1.61 | 1.46 | 1.00 | 0.91 | 0.83 | 0.56 | 0.51 | 0.47 | 0.40 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| gap px | 88 | 73 | 58 | 67 | 40 | 20 | 38 | 13 | 8 | 25 | 2 |
| proportional | 86 | 78 | 64 | 59 | 40 | 36 | 33 | 23 | 21 | 19 | 16 |

## Cause

Node positions are exact: `world_to_display` scales the world point and snaps once. Node heights are not. Every node is `native_graph=True`, so `DisplayEngine._scale_member_content` and the `scaled_span` non-overlap guarantee never run (there is no `::content` child window). A node's height is whatever its widgets add up to, and each piece is rounded on its own:

- node font `round(16z)`, floor 8 (`engine.fonts.node_font_tag`)
- `FramePadding.y` `snap_style(3z)`, `ItemSpacing.y` `snap_style(5z)`, `NodePadding.y` `snap_style(8z)` (`engine.theme`, `layout.node_body_theme`)
- row height `max(round(22z), font + 2·padY)` (`layout.fitted_row_height`)

The rounded value is the same for every row, so the error does not cancel; it multiplies by the row count. Per row (row + item spacing) it is +1.45 px at 0.91, −0.31 at 0.83, +1.14 at 0.51, −0.60 at 0.47, +1.20 at 0.40. PR Manager is about 11 rows, so it comes out +16 px too tall at 0.91 and −6 px at 0.83, and the gap below it loses or gains that much. Widths do not drift because a node's width is one rounded token (`scaled_size(320, z)`).

The `max(...)` in `fitted_row_height`, the 8 px font floor, and the 1 px style minimums bias heights upward at low zoom, which is why stacked nodes nearly touch at 40%.
