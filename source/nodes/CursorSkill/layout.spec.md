# Cursor Skill layout spec

Tokens from `samdesk_ui.layout`. TARGET and REPO are inputs on the left. COMMAND is the output on the right. The dropdown sits on the REPO row. The status word sits on the COMMAND row.

| Element | Tag | Width | Height |
|---|---|---|---|
| skill row | `skill_row` | `W_XL` (320) | `ROW_H` (22) |
| skill dropdown | `skill` | `FLEX` = `fit_width(LAMP)` (296) | `ROW_H` |
| connection lamp | `conn_light_dl` / dot `conn_light` | `LAMP` (16) | `ROW_H` (22), dot centered |
| status line | `status_text` | text | line |
| TARGET in pin | `target.in` | pin | pin |
| REPO in pin | `repo.in` | pin | pin |
| COMMAND out pin | `command.out` | pin | pin |

Preview states: `empty` (no repo, grey, idle), `one` (connected, skill `setup-node`),
`many` (connected, three skills, `beta` chosen), `long` (error, a long skill name).
