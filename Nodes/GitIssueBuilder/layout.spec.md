# Git Issue Builder layout spec

Tokens from `megadesk_contracts.layout`. One GIT sink, then the chat with a lamp on its right.

| Element | Tag | Width | Height |
|---|---|---|---|
| chat | `chat` | `W_XL` (320) | 300 |
| filed lamp | `filed_light_dl` / dot `filed_light` | `LAMP` (16) | `ROW_H` (22) |
| GIT in pin | `git.in` | pin | pin |

The lamp is grey until a git issue is filed, then cyan. The chat keeps the request and wraps it to the box.

Preview states: `empty` (blank chat), `one` (short request), `long` (request wrapped to the box).
