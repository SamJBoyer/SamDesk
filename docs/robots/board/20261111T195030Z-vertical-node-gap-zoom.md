# Vertical gap between stacked nodes wobbles on wheel zoom

## Issue

Wheel zoom kept side-by-side gaps within a pixel or two of `40 · zoom`, but the gap under a tall node jumped on every notch. Positions snap once in `world_to_display`. Widths are one rounded token (`scaled_size`). Heights were not. `native_graph` nodes have no `::content` child, so `DisplayEngine._scale_member_content` and `scaled_span` never run. Each vertical piece rounded on its own (node font `round(16z)` with an 8px floor, `FramePadding.y`, `ItemSpacing.y`, `NodePadding.y`, and `fitted_row_height`'s `max(round(22z), font + pads)`), and a many-row node multiplied that error. At 40% the 8px font floor made stacked nodes touch.

## Change

Vertical metrics floor. Widths still round.

- `samdesk_contracts.zoom.floored_size(base, zoom)` is `max(0, floor(base * zoom))`. `floor_style(value)` is `max(0, floor(value))` with no 1px hairline minimum. `engine.zoom` re-exports both. `snap_style` is unchanged and still used for horizontal metrics and single-value styles (rounding, border, pins).
- `layout.scaled_control_height` is `max(_NODE_FONT_MIN, floored_size(16, zoom)) + 2 * floor(FramePadding.y * zoom)`. `_NODE_FONT_MIN` is 6. `fitted_row_height` for `ROW_H` is that control height and no longer takes `max` with `scaled_size(22, zoom)`. `floor(16z) + 2·floor(3z)` cannot exceed `22z`. Any other row height uses `floored_size`. `fitted_well_height` floors its vertical pad and gap. `_box_height` sends `ROW_H` through `fitted_row_height` and every other height through `floored_size`.
- `layout.apply_theme_zoom` and `engine.theme.apply_theme_zoom` floor the y component of a two-value style (`FramePadding`, `ItemSpacing`, `WindowPadding`, `NodePadding`). The x component still uses `snap_style`. `LayoutScope.apply_zoom` and `CableGraph.apply_zoom_hooks` set recorded heights with `_box_height`.
- `engine.fonts.node_font_tag` is `font_node_{max(6, floor(16 * zoom))}`. `engine.theme.bind_ui_fonts` registers `font_node_6` through `font_node_40`, so `floor(16 * 0.4) = 6` exists.
- `DisplayEngine` appends one static attribute (`{node}::bottom_pad`, spacer `{node}::bottom_spacer`, width 1, height 0) to every hosted node from `apply_member_view`. `tick` calls `_sync_height_pads`. The reference height `H1` is the border height at zoom 1; a node first measured while zoomed stores `natural / zoom`. `natural` is `rect_size` height minus the spacer's configured height. After layout, the spacer becomes `max(0, round(H1 * zoom) - natural)`. A zoom notch settles one frame later: the rect reported in that tick is the previous render, and `_HeightPad.arm` stops that stale sample from being treated as the node growing. If the natural height changes while zoom stays put (a well grows), `H1 += Δnatural / zoom`. The spacer attribute stays visible. Hiding it drops the theme's item spacing and quantizes the pad.

`ROBOTS.md` still says `fitted_row_height` is "the text control's snapped height when that is taller than `scaled_size(ROW_H)`". On the next synthesis, that sentence is: the default row is `scaled_control_height` (floored font plus two floored frame pads), which is never taller than `22 * zoom`.

## Notes

Node packages are unchanged, including `_reserved_pad_height` in PR Manager, Work Dispatcher, Merge Manager, and Model, which still rounds the vertical gap with `snap_style`. A full well's pad height is 0. An empty well's blank can be a pixel taller than the floored gap at a fractional zoom; the outer well height is still `fitted_well_height`. Do not edit those packages to chase a 1px blank unless a well actually scrolls.

The spacer's own item-spacing (the node's `ItemSpacing.y`) is part of `natural` and of `H1`. At zoom 1 the spacer height is 0 and every node is that spacing taller than its widgets. The gap between borders stays proportional because the extra is inside `H1` and scales with the pad. Do not hide the attribute to get that spacing back.

`tests/test_vertical_gap_zoom.py` stacks PR Manager, Work Dispatcher, Switch, and Pulse 40 world px apart, steps `zoom_by` from 1.0 to `ZOOM_MAX` and down to `ZOOM_MIN`, and requires every vertical gap and one side-by-side gap within ±2px of `40 * zoom`, with a gap greater than 2px at 0.4. Pump 3 frames after each notch. `tests/test_zoom.py` covers `floor_style` / `floored_size`. `tests/test_layout_kit.py` checks the floored row stays at or under `22 * zoom`.
