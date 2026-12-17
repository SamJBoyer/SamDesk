# Work Stage layout spec

Tokens from `samdesk_ui.layout`. The sketch in `layout.png` is the pin row: TARGET and COMMAND in, WORK_ORDER out. REPO is the third input, above TARGET, and WHEN (#544) is the first input, above REPO. The face adds the short values and the publish time, which the sketch does not show.

Each value is a label-width button (`snug_face_width`, marked with `mark_label_width`). The longest resting label is `command  unplugged` (a pin with no cable; a cabled pin with no value says `empty`). One gap says `unplugged: command` or `empty: command`. Several say the bare word. The output word is right-aligned so it sits by the pin.

| Element | Tag | Width | Height |
|---|---|---|---|
| when label | `when` | snug face | `ROW_H` |
| repo value | `repo` | snug face | `ROW_H` |
| target value | `target` | snug face | `ROW_H` |
| command value | `command` | snug face | `ROW_H` |
| work order label | `work_order` | snug face | `ROW_H` |
| status | `status` | snug face | `ROW_H` |
| WHEN in | `when.in` | pin | pin |
| REPO in | `repo.in` | pin | pin |
| TARGET in | `target.in` | pin | pin |
| COMMAND in | `command.in` | pin | pin |
| WORK_ORDER out | `work_order.out` | pin | pin |

Preview states: `empty` (every input unplugged), `one` (a short repo, branch, and command, and a publish time), `long` (values that do not fit; the row keeps the role and the tooltip keeps the rest).
