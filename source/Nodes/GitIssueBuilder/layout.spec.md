# Git Issue Builder layout spec

Tokens from `samdesk_contracts.layout`. The GIT sink holds the header row. The prompt, findings, and actions sit under it.

| Element | Tag | Width | Height |
|---|---|---|---|
| model | `model` | `FLEX` | `ROW_H` |
| status light | `stat_dl` / dot `stat` | `LAMP` (16) | `ROW_H` (22) |
| prompt | `chat` | `W_XL` (320) | `well_height(3)` |
| findings | `findings` | `W_XL` (320) | `well_height(3)` |
| check | `check` | `W_S` (170) | `ROW_H` |
| file | `file` | `FLEX` | `ROW_H` |
| GIT in pin | `git.in` | pin | pin |

Preview states: `empty` (blank prompt, dim light), `one` (short request), `long` (wrapped request plus findings).
