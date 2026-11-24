# Cable spec: flat string dicts, WHEN is the only event

## Issue

#488. A seated TARGET or COMMAND cable shows `missing` until the supplier commits (#487). The cause is the coupling in `docs/policies/cable-value.md`: producers `bus.write` only on commit, because Work Stage dispatches whenever the repo / target / command strings change.

## Change

Recorded the cable rule. No bus, node, or graph behavior changed.

- `docs/policies/cable-value.md` is the rule. DATA is one flat `dict[str, str]` the producer holds live. WHEN carries nothing and `emit()` is the only event. Work Stage merges input dicts, refuses a repeated key, and mints `order_id` on a WHEN only when the merge differs from `_published`.
- `docs/policies/node-style.md` (Cables → Values) states that rule and leaves the brightness table as what `paint_links` does until the engine ticket.
- `source/contracts/README.md` (Cable values) names `cable_value.py` (`check`, `encode`, `decode`, `merge`, `CableCollision`). That module is not in the tree yet.

## Notes

The six tickets in the policy are separate changes. Ticket 2 closes #487. This card does not.

`docs/robots/ROBOTS.md` was not edited. It still describes string broadcasts, `deliver_json`, and the older Work Stage. `docs/humans/` was not edited.

`CableGraph.write` still stores any value. `broadcast_*` still writes a bare string. Freehand still commits on Ctrl+Enter. Work Stage still has no WHEN pin and still publishes from `_consider`. Do not half-apply the policy beside an unrelated edit.
