# Delete PRManager

## Issue

The review board node is gone. It listed open pulls GitHub marked mergeable, checked them out, and could close them. Nothing else in the catalog does that job.

## Change

Removed `source/nodes/PRManager/` and `tests/test_pr_manager.py`. Dropped the costume, the `pr_manager` alias in `canonical_node_name`, and the catalog mark in `source/canvas/engine/icons.py`. `tests/conftest.py` no longer puts that package on `sys.path`.

`list_merge_prs` still accepts `MERGE_CHECK_SUCCESS` (`mergeable: true`). Merge Resolver is the only node that calls it, and it asks for `MERGE_CHECK_FAILURE`. The human-gate module docstring no longer names PR Manager.

`graphs/mega_cloud.json` lost the `pr_manager` member (`3cea7867-c95f-4ed5-b497-bc6d9f4ce02a`) and the when and gh cables that landed on it. A saved graph that still names the node is skipped on load, the same as any other uninstalled `node_name`, and cables to that member are dropped.

`tests/test_vertical_gap_zoom.py` stacks Merge Resolver in the slot the review board used. `tests/test_fe_log.py` logs two Merge Resolver lines.

## Notes

`docs/robots/ROBOTS.md` still describes PRManager, lists `pr_manager` among the legacy ids, and tells the harness not to fire `open_pr`, `vscode`, or `cursor`. `docs/humans/features.md` still has a Show PRs row. `docs/bugs/vertical_node_gap_wobbles_on_zoom.md` still cites the old measurement. Older board cards name the node. Those files were left as written.

`PR_SCOPE_ROOT` was only read by this node. `SCOPE_ROOT` and `default_scope_root()` stay for other clones.
