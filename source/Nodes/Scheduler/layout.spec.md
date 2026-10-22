# Scheduler layout spec

Tokens from `samdesk_contracts.layout`. The WORK sink holds the mode row. The queue sits under it. The WORK source is the last pin.

| Element | Tag | Width | Height |
|---|---|---|---|
| mode | `mode` | `FLEX` | `ROW_H` (22) |
| depth | `max_depth` | `W_XS` (160) | `ROW_H` |
| status light | `stat_dl` / dot `stat` | `LAMP` (16) | `ROW_H` (22) |
| queue | `queue` | `W_XL` (320) | `well_height(MAX_DEPTH)` |
| job row | `job_<id>` / `job_lamp_<id>` | flex + lamp | `ROW_H` |
| remove | `remove` | `W_XL` (320) | `ROW_H` |
| WORK in pin | `work.in` | pin | pin |
| WORK out pin | `work.out` | pin | pin |

Preview states: `empty` (serial, empty well), `one` (serial), `long` (parallel, depth 4).
