# ark.json conflict markers

## Issue

Headless CI on the runner protocol pull request failed because `graphs/ark.json` is not valid JSON. The merge commit "fixed collision" saved the conflict markers. `tests/test_tracked_graphs.py` and `tests/test_secret_policy.py` both read that file.

## Change

The markers are gone. The Pulse keeps the layout save: `TIMER_SEC` `1.0`, `TIMER_ON` `0`. The task cable keeps kind `task`. The target cable from GhAccessNode to MergeResolver, which the other side of the merge added, stays in the file.

## Notes

That target cable is what lets Merge Resolver see a branch on a base other than the default. Do not drop it while cleaning the graph. The graph document shape did not change.
