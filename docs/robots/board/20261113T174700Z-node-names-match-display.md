# Node names match their display titles

## Issue

Package folders and catalog ids still used the old names (`WorkDispatcher`, `git`, `cloud_factory`, `PullNumber`, …) after the title bars had moved to the current display names.

## Change

Each node's folder, `SamDesk.nodes` entry-point key, and `FeSpec` / `BeSpec` name is the camel-case form of its title:

| Display | Name |
| --- | --- |
| TICKET DISPATCHER | TicketDispatcher |
| CURSOR CLOUD FACTORY | CursorCloudFactory |
| CURSOR REMOTE FACTORY | CursorRemoteFactory |
| MERGE RESOLVER | MergeResolver |
| PRMANAGER | PRManager |
| GH ACCESS NODE | GhAccessNode |
| FOLDER | Folder |
| ISSUEBUILDER | IssueBuilder |
| PULSE | Pulse |
| MODEL | Model |
| WORKSTAGE | WorkStage |
| SWITCH | Switch |
| WEBHOOK | Webhook |
| PRNUMBER | PRNumber |
| VISIONBOARD | VisionBoard |

Costume keys and catalog icon marks use those names. Saved graphs under `graphs/` store the new `node_name`. `canonical_node_name` in `samdesk_contracts.chrome` still accepts the old catalog id, so a graph or `drop("git")` resolves to `GhAccessNode`.

Python modules stayed (`git_app`, `work_dispatcher_app`, `CloudFactoryManager`, `pull_number`). The number helper in PR Number stayed `pull_number` so it does not collide with the `PRNumber` class. Cable kinds (`gh`, `model`, `folder`, `git` as a saved kind) were not renamed.

## Notes

`docs/robots/ROBOTS.md` and the root `README.md` still use the old folder names and catalog ids. Root `AGENTS.md` now points at `source/Nodes/CursorCloudFactory` and `source/Nodes/CursorRemoteFactory`. Canvas tests were not re-run. `tests/test_gate_public_api.py` still fails because its dispatch fake does not accept `pin=`; that call was already on the gate nodes.
