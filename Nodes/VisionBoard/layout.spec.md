# Vision board layout spec

Tokens from `megadesk_contracts.layout`. Two tool rows and a list well. The well is one row per sticky or frame (one row reading `clear` when the board is empty) and does not scroll.

| Element | Tag | Width | Height |
|---|---|---|---|
| add row | `add_row` | `W_XL` (320) | `ROW_H` |
| note button | `note_btn` | `W_S` (170) | `ROW_H` |
| frame button | `frame_btn` | `FLEX` | `ROW_H` |
| edit row | `edit_row` | `W_XL` (320) | `ROW_H` |
| hue button | `hue_btn` | `W_S` (170) | `ROW_H` |
| cut button | `cut_btn` | `FLEX` | `ROW_H` |
| board well | `board` | `W_XL` (320) | `well_height(rows)` |
| sticky lamp | `note_lamp_<id>` | `LAMP` (16) | `ROW_H` |
| sticky text | `note_text_<id>` | `FLEX` | input |
| frame lamp | `frame_lamp_<id>` | `LAMP` (16) | `ROW_H` |
| frame name | `frame_text_<id>` | `FLEX` | input |

Preview states: `empty` (the word clear), `one` (one sticky), `many` (a frame and two stickies), `long` (one long sticky).
