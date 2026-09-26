# Folder layout spec

Draft for review. Tokens from `megadesk_contracts.layout`. One body row plus
the FOLDER pin row, the same frame as Git so the two sit together.

| Element | Tag | Width | Height |
|---|---|---|---|
| folder row | `folder_row` | `W_XL` (320) | `ROW_H` (22) |
| grant dropdown | `folder` | `FLEX` = `fit_width(LAMP)` (296) | `ROW_H` |
| grant lamp | `grant_light_dl` / dot `grant_light` | `LAMP` (16) | `ROW_H` (22), dot centered |
| FOLDER out pin | `folder.out` | label | text line |

The dropdown lists this computer's grant names (LIST_FOLDERS); picking one
calls SET_FOLDER. `W_XL` keeps a 32-character name, the longest a grant may
have, from being cut off.

Lamp: cyan (`STATUS_LIVE`) granted on this computer, amber (`STATUS_WARN`)
the graph names a grant this computer lacks, grey (`MUTED`) no folder.

FOLDER pin: hollow triangle in `SIGNAL`. Like Git, it carries a name, so it
reuses cyan. The cable lights up while a name is set.

Preview states: `empty` (no grants, grey), `one` (`notes`, cyan), `many`
(three grants, `inbox` picked, cyan), `long` (a 32-character name this
computer does not grant, amber).
