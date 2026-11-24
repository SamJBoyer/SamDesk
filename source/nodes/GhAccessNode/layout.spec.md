# GH Access Node layout spec

Tokens from `samdesk_ui.layout`. The REPO pin is the URL row. The TARGET pin is the branch row.

| Element | Tag | Width | Height |
|---|---|---|---|
| url row | `url_row` | `W_XL` (320) | `ROW_H` (22) |
| repo url input | `git_url` | `FLEX` = `fit_width(LAMP)` (296) | `ROW_H` |
| connection lamp | `conn_light_dl` / dot `conn_light` | `LAMP` (16) | `ROW_H` (22), dot centered |
| branch row | `branch_row` | `W_XL` (320) | `ROW_H` (22) |
| branch dropdown | `branch` | `FLEX` = `fit_width(LAMP)` (296) | `ROW_H` |
| branch pad | `branch_pad` | `LAMP` (16) | `ROW_H` (22), lines the field up with the url |
| REPO out pin | `repo.out` | pin | pin |
| TARGET out pin | `target.out` | pin | pin |

Preview states: `empty` (no url, lamp unlit), `one` (reachable repo, green, branch `main`),
`long` (long url, red, branch `main`).
