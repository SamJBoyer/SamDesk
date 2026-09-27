# Git Issue Builder layout spec

Tokens from `megadesk_contracts.layout`. The GIT sink holds the header row. The chat sits under it.

| Element | Tag | Width | Height |
|---|---|---|---|
| model | `model` | `FLEX` | `ROW_H` |
| status light | `stat_dl` / dot `stat` | `LAMP` (16) | `ROW_H` (22) |
| chat | `chat` | `W_XL` (320) | 300 |
| GIT in pin | `git.in` | pin | pin |

Preview states: `empty` (blank chat, dim light), `one` (short request), `long` (wrapped request).
