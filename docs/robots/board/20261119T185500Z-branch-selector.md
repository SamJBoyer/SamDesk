# Branch Selector replaces Test Dispatcher

## Issue

Part of #431, wave 2. Test Dispatcher listed open pulls and sent a local skill as a work order, then held the row while that order was in hand. The same job is now composed: a branch on TARGET, a command, then Work Stage and Task Stage. The node itself should only pick the branch.

## Change

- Package `source/nodes/BranchSelector`, catalog name `BranchSelector`, title `BRANCH SELECTOR`. Modules are `branch_selector_{app,node,actions}`. `canonical_node_name("TestDispatcher")` is `BranchSelector`. A graph that still names `TestDispatcher` loads as this node. `SKILL` is not a parameter, so it is dropped on load (`tests/test_legacy_aliases.py`). `graphs/samdesk.json` no longer stores `SKILL` or a work-order cable from this node.
- Pins are REPO and WHEN in, TARGET and WHEN out. The old work-order output, the skill combo, and the in-hand claim (`InHand`, `pulls_in_hand`) are gone. `tests/test_test_dispatcher.py` and `tests/test_test_dispatcher_flow.py` went with them.
- The header is three boxes, PR, Green, and Red, plus max depth. PR off lists every branch and refuses Green and Red (the buttons stay disabled, and `SET_GREEN_BOX` / `SET_RED_BOX` return false). PR on lists branches with an open pull. Green is `mergeable: true`, Red is `mergeable: false`. Neither shows every open pull, including `mergeable: null`. Both show the scored pulls and leave the unscored ones off. A row shows the branch, and the pull number with a lamp when it has one.
- The boxes are buttons, not Dear PyGui checkboxes. A checkbox label does not double with the node font (a fixed 4px stays put), so the layout check fails at 2x. The button width is the label width and scales. A checked PR box lifts toward paper. A checked Green or Red box takes a share of that status color.
- A row calls `broadcast_target` with the branch name, then `emit_when` once. `SEND_TICKETS` is that path. `LIST_TICKETS` returns `{id, branch, pr, mergeable}` and `id` is the branch name. `POLL_REMOTE` and the WHEN input refresh.
- The fetch is `list_branches` and `list_open_prs(..., resolve_mergeable=True)`. The list endpoint leaves `mergeable` null, so scoring reads each pull. Both calls send the stored ETag. A 304 keeps the list and does not score again. A rate limit keeps the list and says `Rate limit exceeded`. `PR`, `GREEN`, `RED`, and `MAX_DEPTH` are the graph parameters.

## Notes

`docs/robots/ROBOTS.md` was not edited. Headless pytest: 1063 passed. Canvas pytest under Xvfb: 336 passed and 1 skipped before the MCP assertion was loosened (WHEN fades below 1 after the send); that test passed on its own after. Layout checks for `empty`, `one`, `many`, and `long` at 1x and 2x passed.
