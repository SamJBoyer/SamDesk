# MergeResolver reads the cabled TARGET base

## Issue

Merge Resolver listed conflicting pulls only when they targeted `dev`. `_fetch_rows` called `list_merge_prs` with no `base`, and that argument defaults to `DEFAULT_STARTING_REF` (`dev`) and is sent as `base=` on `GET /pulls`. SamArk's open pulls target `main`, so the board stayed on "Connected · all clear".

On 2026-11-23, `SamJBoyer/SamArk` pull #15 is still open into `main` with `mergeable: false` and `mergeable_state: dirty` (draft, "Docs audit fixes"). `GET /pulls?base=main` includes it. `GET /pulls?base=dev` returns no open pulls. The desk token is not on this machine (the repo is private; the cloud token gets 404), so that check used the owner's GitHub connection, not a live Merge Resolver poll.

## Change

- Merge Resolver has a TARGET sink. A cabled branch is `base` on `list_merge_prs`, and the fallback `row.base` in the fix instructions. The TARGET row shows that name (`main`, or `every base`). A long branch is shortened on the face; the lamp tooltip, the status tooltip, and the row tooltip keep the whole name (`base main`, or `every base`).
- No TARGET, a blank cable, or a TARGET that is `#N` or an issue URL lists every base (`base=None` omits the query key). It does not assume `dev`, and it does not use the repository's default branch. That default was removed because this desk's GitHub default is `main` while merge work lands on `dev` (`20261119T035854Z-empty-ref-without-target.md`). Using it here would hide SamDesk `dev` conflicts the same way `dev` hid SamArk `main` conflicts. Callers that omit the argument still get `dev`.
- An issue-shaped TARGET is ignored. The status tooltip and the lamp tooltip say `{text} is an issue, not a branch`.
- Changing TARGET clears rows from the old base and does not fetch. The next WHEN poll reads the new base. A poll result tagged with a base this board is no longer reading is dropped.
- `graphs/ark.json` cables Gh Access `target` into Merge Resolver `target`, sets that node's `GIT_URL` to `https://github.com/SamJBoyer/SamArk.git` and `BRANCH` to `main`, and arms the Pulse that feeds Merge Resolver (`TIMER_ON` `1`, `TIMER_SEC` `30`).

## Tests

`tests/test_merge_resolver_target.py` covers a cabled `main` (the spy sees `base="main"` and pull 15 appears), no TARGET (the spy sees `base=None` and both bases appear), a TARGET change that clears until the next WHEN, an issue-shaped TARGET, and fix instructions that use the cabled branch when the row has no base. `tests/test_human_gate_github.py` covers the `dev` default versus `None`. Layout checks for Merge Resolver passed, and `tools/scripts/node_preview.py MergeResolver` was read at 1x and 2x (empty, one, many, long).
