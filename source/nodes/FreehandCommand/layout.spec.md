# Freehand Command layout spec

Tokens from `samdesk_ui.layout`. The COMMAND pin is the lamp row, so the pin sits at the top of the body. Hovering the lamp says `committed` or `edited`. `mark` keeps that word and is not drawn. The prompt fills the rest.

| Element | Tag | Width | Height |
|---|---|---|---|
| status lamp | `lamp_dl` / dot `lamp` | `LAMP` (16) | `ROW_H` (22) |
| prompt | `prompt` | `W_XL` (320) | `well_height(10)` |
| COMMAND out pin | `command.out` | pin | pin |

Preview states: `empty` (blank, idle lamp), `one` (one line, committed), `many` (three lines), `long` (a long line).
