# ark.json conflict markers

## Issue

`graphs/ark.json` on `dev` contained unresolved conflict markers from the overlapping-cables merge (`<<<<<<< HEAD` against `8719ccb`). The headless check reads every tracked graph, so `tests/test_tracked_graphs.py` and `tests/test_secret_policy.py` failed with `ark.json: not valid JSON (line 67)`.

## Change

The markers are gone. Pulse stays at the graph edit (`TIMER_SEC` `1.0`, `TIMER_ON` `0`). The task cable uses kind `task`. The Git target cable into Merge Resolver is kept; that link arrived on `dev` with the Merge Resolver target input and was the other side of the conflict.

## Notes

`docs/robots/ROBOTS.md` was not edited.
