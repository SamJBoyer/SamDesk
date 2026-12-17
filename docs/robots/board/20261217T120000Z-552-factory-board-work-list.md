# Factory board WORK list, held orders across a restart, quiet polls

## Issue

#552 (wave 0 of #548, "Claude factories"). The audit's dispatch bugs, fixed before two new factories inherit them. Branch `claude/552-factory-board-work-list`, PR into `dev`. Closes #552.

## Changes

- `samdesk_contracts/runner/factory.py` (`_split_orders`): the WORK hashes are sorted newest first by their `created` time, every unsettled order is kept, and only the settled ones are cut to `WORK_RECENT` (12). Before, `list_work` came back in SCAN order and `[:12]` cut it, so a new queued order could be missing from `LIST_QUEUED_ORDERS` (and `REMOVE_QUEUED_ORDER` returned False) while the completed column showed random old orders. The second `list_work()` loop was dropped: `list_work(input_id=...)` already includes hashes with no owner. The settled lookup is one pipeline for all hashes (`_remembered_outcomes`), not one `HGETALL` each. A hash that does not parse as an order is queued, or completed when it is settled.
- `samdesk_contracts/runner/factory.py` (`_apply_poll`): `changed()` only when `state()` differs from before the poll. Each poll used to publish a full member snapshot (994 events in 6 minutes live).
- `samdesk_contracts/wire/work.py`: `dispatch_work` stamps `created` (epoch seconds, kept when an order is forwarded); `created_at(fields)` reads it, `0.0` for a hash without one. `SETTLED_WORK_TTL_SEC` (30 days) and `expire_settled_work`.
- `samdesk_contracts/wire/cloud.py` (`publish_finished`): puts that TTL on the `WORK:<order_id>` hash of the order it settles. Every settlement goes through it (back-end, board remove/abort, reject, handoff), so both factories and the board are covered. An unsettled hash, including an orphan from an undelivered order, never expires.
- `CloudFactoryManager`: `_persist_queue`, `_queue_ids` and `_requeue_open_orders` moved up from `CloudRemoteManager` (which now inherits them; its `poll_orders` override is gone). `poll_orders` recovers `CLOUDQUEUE:<input_id>` after ingesting and writes it back at the end. A launch that is waiting out a retryable startup error is no longer lost in a restart (it sat queued with `starting=True` forever).
- Docs: `source/contracts/redis/README.md` (CLOUDQUEUE for both factories, `created`, the keep-for window), both factory READMEs.

## Why the TTL is 30 days, and how a duplicate launch is ruled out

TTL readers checked: the board (`list_work`), `claims.issue_claims` (IssueSelector, MergeResolver), the Cloud manager (`load_work` at launch), the Remote manager (`_requeue_open_orders`). CursorCloud/CursorRemote runtimes never read WORK. `issue_claims` is the reason the window is long: once the live run is dropped, the WORK hash is the only record of which issue an order was for (`CLOUDSETTLED` carries no issue), so a short TTL would free the ticket of a handed-off pull request that is still open. After 30 days that order no longer holds its number.

Recovery launches an id from the queue only if its hash still exists, is addressed to this input, parses, has no `CLOUDRUN`/`REMOTERUN` run (`run_for_order`) and no `CLOUDSETTLED` row or stream outcome (`settled_order`). Settled hashes may expire, but the check is on the settlement, not on the hash. Launched, running, aborted (error), rejected (cancelled), failed, handed off and startup-error orders are each a test and launch nothing, even with a stale or duplicated id in the queue. Leftover hashes that never reached the queue are never scanned.

## Tests

`tests/test_factory_board_work_list.py` (new, in-memory Redis, no server, no agent launched; 20 tests): `created` stamp; new orders listed and removable after 30 settled ones; completed column is the 12 newest settled; unsettled old and legacy (no `created`) orders never cut; unowned hash listed once; TTL on settled and not on unsettled WORK hashes, none on `CLOUDSETTLED`; a claim still holds inside the window; no `changed()` on identical polls, two on a Redis down/up; retry-then-restart launches exactly once; six "held id but already launched or settled" cases launch nothing; expired/foreign/unlisted hashes are not recovered; a recovered order is not launched twice; the Remote factory still recovers in order. 15 of the 20 fail on `origin/dev` source (the rest are guards).

Also run, against a private throwaway Redis: `test_factory_models`, `test_cloudremote_flow`, `test_issue_lifecycle`, `test_dispatch_lockin`, `test_wire_contract`, `test_humangate_flow`, `test_board_models`, `test_composed_chains`, `test_stage_models` (`-m "not canvas"`): 183 passed. The canvas-marked factory flow tests could not run on this host (timeouts connecting).

## Review round (same PR)

- Orphans: the board marks an unsettled order that is on no `CLOUDQUEUE` line, has no run and is over 90 s old as `undelivered` (`STATUS_UNDELIVERED`). It is not `starting`, `REMOVE_QUEUED_ORDER` settles it as cancelled, and nothing launches it. The manager persists the line before launching so a slow launch is never taken for an orphan. Hashes without `created` are not judged.
- Retry state: `CLOUDQUEUEMETA:<input_id>` holds `attempts` and an epoch `retry_at` per held order; recovery restores both. A crash-looping back-end now spends its three attempts across restarts.
- Claims: `publish_finished` copies `issue`, `repo_url`, `repo` from the WORK hash onto `CLOUDSETTLED` (not the stream), and `issue_claims` also reads targets from settled rows, so the TTL can no longer release a claim. Cost: one extra scan of `CLOUDSETTLED:*` per claims read.
- Crash between mint and record: `on_agent` writes the `CLOUDRUN` hash the instant Cursor returns an id (`runtime.py` `_notify_agent`), so the gap is from the `create` call to that write. `CLOUDLAUNCHING:<order_id>` is written before the launch call (a failed write blocks the launch) and cleared when the launch answered (agent recorded, `AgentStartupError`, `AgentError`). A leftover mark settles the order as `error`, `agent_id` `launch-unknown`, and never relaunches. Any other exception leaves the mark. The existing `_drop_run` on `AgentStartupError` is unchanged: a startup error after `create` succeeded (send refused) still cancels the agent and drops the run, as before.
- `_persist_queue` writes only when the line or retry state changed. A start-up sweep (once, at most 5000 settled rows) sets the TTL on settled WORK hashes that have none, after backfilling their ticket onto the settled row.
- Tests added: retry time and attempts across a restart, attempt limit across restarts, write-on-change, undelivered/unusable orders (not starting, removable, never launched), crash after mint, no mark after an answered launch, claim past WORK expiry, sweep (legacy backfill, bounded, once). 30 tests in the file; 197 passed with the other suites on a private Redis (`-m "not canvas"`).

## Follow-ups

- An unsettled order is never cut now, so an orphan stays on the list (as `undelivered`) until someone removes it. Legacy orphans with no `created` are not flagged.
- An order settled before CLOUDSETTLED existed, and outside the 12-entry stream window, would show as queued. Not seen in live data.
