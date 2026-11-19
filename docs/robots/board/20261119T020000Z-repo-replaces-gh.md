# REPO replaces GH; GhAccessNode branch dropdown and TARGET pin

## Issue

Part of #413, wave 2. The repo cable was still kind `gh`. GhAccessNode broadcast only a URL, so nothing on the graph could name a branch. The vocabulary wave had already added `repo` and `target`.

## Change

- GhAccessNode's source pin is `repo` and carries the repository URL. A branch dropdown under the URL lists that repo's branches (`list_branches` in `samdesk_contracts.human_gate`, through `github_request`). Choosing one broadcasts the branch name on a `target` output. The choice is the `BRANCH` graph parameter. Changing the URL clears it and refetches. The list rides the existing poll: same ETag, `poll_wait_sec`, and connection lamp. A branch-list failure or rate limit moves that lamp.
- TicketDispatcher, MergeResolver, TestDispatcher, and IssueBuilder take a `repo` sink and read `connected_repo`. The URL they use is unchanged.
- Kind `gh` is not offered. A saved pin or kind `gh`, and a saved pin or kind `git`, seats on `repo` (`graph_model._read_connection`, `_SEAT_ON`, MCP `_SEATS_ON`). Shipped graphs under `graphs/` still store `gh`; load rewrites them.
- The MCP `connect` description and the build-workflow prompt list `repo`, not `gh`.

## Notes

`docs/robots/ROBOTS.md` still describes a GH pin and `connected_gh_url`. That file was not edited. `list_branches` stops at `ISSUE_LIST_LIMIT` (100), the same cap as the other GitHub lists; a longer list is an error and the lamp goes red. `FakeGh.branches` is the canned list (empty unless a test sets it).
