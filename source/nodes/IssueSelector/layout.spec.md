# Issue Selector layout spec

Tokens from `samdesk_ui.layout`. The REPO input holds the status row. The TARGET input holds the label and the depth beside the output ring. The ticket well rides on `target.out`, so that pin sits on the list. WHEN shares the title so the empty pin does not open a band. The other three outputs are one `_PIN_SLOT` each: under the status, between the controls and the list, and under the list.

| Element | Tag | Width | Height |
|---|---|---|---|
| status row | `status_row` | lamp | `ROW_H` (22) |
| connection lamp | `conn_light_dl` / dot `conn_light` | `LAMP` (16) | `ROW_H` (22) |
| band | `band` | `W_XL` (320) | max(`ROW_H`, `MUX`) |
| label row | `label_row` | `W_XL` − `MUX` − gap | `ROW_H` |
| target label | `label_combo` | `FLEX` | `ROW_H` |
| max depth | `max_depth` | `W_XS` (160) | `ROW_H` |
| output ring | `mux` | `MUX` (26) | `MUX` (26) |
| ticket well | `ticket_scroll` | `W_XL` (320) | `well_height(MAX_DEPTH)` |
| REPO in | `repo.in` | pin | pin |
| TARGET in | `target.in` | pin | pin |
| WHEN in | `when.in` | pin | pin |
| WORK_ORDER out | `work_order.out` | pin | `_PIN_SLOT` (13) |
| COMMAND out | `command.out` | pin | `_PIN_SLOT` (13) |
| TARGET out | `target.out` | pin | the ticket well |
| WHEN out | `when.out` | pin | `_PIN_SLOT` (13) |

The ring is `layout.cable_mux`. Positions, clockwise from the top: `work_order`, `command`, `target`. One is live. `MUX` saves that name. Hovering the ring names the mode and what a row press still needs (`WORK_ORDER mode · factory picks the branch`). The connection lamp carries a poll or a dispatch. `status_text` keeps that value and is not drawn. WHEN out fires after a press that sent. Its pin is the slot under the list.

Preview states: `empty` (no tickets), `one`, `many`, `long`.
