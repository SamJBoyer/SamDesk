# Ticket node names

## Issue

The ticket board was still titled Work Dispatcher and the conflict board was still titled Merge Manager. Ticket Dispatcher's `layout.png` still showed three pins in a row and only the target-label control.

## Change

Title bars are `TICKET DISPATCHER` and `MERGE RESOLVER` (`samdesk_contracts.chrome`). Catalog ids stay `work_dispatcher` and `merge_manager`. Package folders stay `source/nodes/WorkDispatcher` and `source/nodes/MergeManager`. Classes stay `WorkDispatcher` and `MergeManager`.

`source/nodes/WorkDispatcher/layout.png` is the new wireframe: GH sink above the When sink on the left, target label and max depth in the header, whatwhy source on the right, ticket list below. The live node already has those controls. The When sink stays on the title row and the GH sink stays on the status row. Putting both sinks on empty rows stacked them on the same pixels. Moving the empty When pin into the body dropped layout coverage under 70 percent.

Prose that names the products now says Ticket Dispatcher and Merge Resolver. Path strings and the `NODES` folder keys in `tests/test_gate_public_api.py` are unchanged.

## Notes

`docs/robots/ROBOTS.md` and the repo-root `README.md` were not edited. They still say WorkDispatcher, MergeManager, and title MERGEMANAGER until the next synthesis. Existing board cards were left as written.
