# Freehand Command layout spec

Tokens from `samdesk_ui.layout`. The COMMAND pin sits at the top of the body. The prompt fills the rest.

| Element | Tag | Width | Height |
|---|---|---|---|
| prompt | `prompt` | `W_XL` (320) | `well_height(10)` |
| COMMAND out pin | `command.out` | pin | pin |

Preview states: `empty` (blank box), `one` (one line), `many` (three lines), `long` (a long line).
