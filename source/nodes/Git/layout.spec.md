# Git layout spec

Tokens from `samdesk_contracts.layout`. One body row plus the GIT pin row.

| Element | Tag | Width | Height |
|---|---|---|---|
| url row | `url_row` | `W_XL` (320) | `ROW_H` (22) |
| repo url input | `git_url` | `FLEX` = `fit_width(LAMP)` (296) | `ROW_H` |
| connection lamp | `conn_light_dl` / dot `conn_light` | `LAMP` (16) | `ROW_H` (22), dot centered |
| GIT out pin | `git.out` | label | text line |

Preview states: `empty` (no url, grey lamp), `one` (reachable repo, green),
`long` (long url, red). A check in flight pulses blue; rate limit stays orange.
