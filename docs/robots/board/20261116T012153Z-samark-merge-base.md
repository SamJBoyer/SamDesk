# SamArk conflicts stay off Merge Resolver

## Issue

Open pulls on `SamJBoyer/SamArk` that GitHub cannot merge do not appear on Merge Resolver.

## What the node asks for

`MergeResolver._fetch_rows` calls `list_merge_prs` with `MERGE_CHECK_FAILURE` and no `base`. That default is `DEFAULT_STARTING_REF` (`dev`) in `samdesk_contracts.wire.factory`. The GitHub list is `state=open` plus `base=dev`, then each pull is kept only when `GET /pulls/{n}` says `mergeable: false`. A clean pull, a pull GitHub has not scored, and a pull into any other base never get a row.

## What SamArk actually has

The repo's default branch is `main`. On 2026-11-16 it had 7 open pulls, all into `main`. None had check runs. Five are conflicts (`mergeable: false`, `mergeable_state: dirty`): 48, 19, 18, 16, and 15. 57 is clean. 56 was still `unknown` on the first read and was not in the failure list once scored.

`list_merge_prs(..., base="dev")` returned no pulls. The same call with `base="main"` returned 48, 19, 18, 16, and 15.

## Change

None. The filter is doing what it was built to do for SamDesk's `dev` branch. SamArk's conflicting pulls target `main`, so the node never receives them.
