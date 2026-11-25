# Cable values are flat string dicts

## Issue

#488. The rule in `docs/policies/cable-value.md` is now what the bus and the nodes do. A seated TARGET or COMMAND cable no longer waits for a commit before it has a value (#487 stays open until that face is confirmed in the operator canvas; the Work Stage path that caused it is the WHEN merge).

## Change

- `samdesk_contracts.cable_value`: `check`, `encode`, `decode`, `merge`, `CableCollision`. `CableGraph.write` stores only a flat `dict[str, str]` and publishes `_values_snapshot` / `_seated_snapshot` for worker threads. A refused value is logged and dropped. `deliver` and `bind_json` are gone. `paint_links` lights a DATA cable when any field is non-blank. WHEN still fades by magnitude, and that float is paint, not a payload.
- Producers hold the current dict. Freehand Command is the box (`instructions` / `title`); the commit lamp and Ctrl+Enter are gone. Branch Selector holds `{"ref"}`. Issue Selector holds `{"issue"}` or a command dict. GH Access, Cursor Skill, Model, and Folder hold `repo_url`, `ref`, `instructions`, `model`, and `name`.
- Work Stage has a WHEN input. It merges on that event, posts once per new merge, and names a repeated key (`blocked — {key}`). The face says `unplugged` or `empty`, never `missing`, for a gap. Task Stage prefixes `Act on #N` in `assemble_package` when the order carries `issue`.
- Webhook holds `delivery`, `action`, `number`, `title`, `merged`, and `packet_path`. PR Number reads that dict each frame.
- Saved graphs whose Task Stage or Issue Selector WHEN input was open now have a Pulse with `TIMER_ON` `0` cabled into it.

## Notes

`docs/robots/ROBOTS.md` and `docs/humans/` were not edited. `dispatch_work` still aliases `repo` → `repo_url` and `ticket` → `issue` when the target key is absent. `signal`, `gate`, and `color` remain kinds; no catalog node writes them.
