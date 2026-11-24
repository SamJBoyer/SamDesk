# Issue Selector layout spec

Tokens from `samdesk_ui.layout`. The REPO input holds the status row. The TARGET input holds the label and the depth beside the output ring, and the ticket well under that row. WHEN shares the title so the empty pin does not open a band.

| Element | Tag | Width | Height |
|---|---|---|---|
| status row | `status_row` | lamp + text | `ROW_H` (22) |
| connection lamp | `conn_light_dl` / dot `conn_light` | `LAMP` (16) | `ROW_H` (22) |
| status | `status_text` | text | `ROW_H` |
| band | `band` | `W_XL` (320) | max(`ROW_H`, `MUX`) |
| label row | `label_row` | `W_XL` − `MUX` − gap | `ROW_H` |
| target label | `label_combo` | `FLEX` | `ROW_H` |
| max depth | `max_depth` | `W_XS` (160) | `ROW_H` |
| output ring | `mux` | `MUX` (26) | `MUX` (26) |
| ticket well | `ticket_scroll` | `W_XL` (320) | `well_height(MAX_DEPTH)` |
| REPO in | `repo.in` | pin | pin |
| TARGET in | `target.in` | pin | pin |
| WHEN in | `when.in` | pin | pin |
| WORK_ORDER out | `work_order.out` | pin | pin |
| COMMAND out | `command.out` | pin | pin |
| TARGET out | `target.out` | pin | pin |
| WHEN out | `when.out` | pin | pin |

The ring is `layout.cable_mux`. Positions, clockwise from the top: `work_order`, `command`, `target`. One is live. `MUX` saves that name. WHEN out is the pin under the ring. It fires after a press that sent.

Preview states: `empty` (no tickets), `one`, `many`, `long`.
