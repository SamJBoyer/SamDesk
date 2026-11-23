Status (2026-11-13): fixed on dev (commit c088ecb). TicketDispatcher's claim logic is now `samdesk_contracts.wire.claims` (`issue_claims`, `SessionOrders`). MergeResolver rebuilds `_stale` from claims on every poll (`handoff_holds=False`, so a finished fix frees the row), keeps presses newer than the poll, and shows a failed fix as armed with `last fix: <reason>` in the tooltip. Tests in `tests/test_issue_lifecycle.py` cover restart, failure, handoff, and the press/poll race.

# MergeResolver's "fixing" mark lives only in memory: stuck after a failed agent, lost on restart

Found 2026-11-13 in a read-only sweep. Deferred: this is the same question as
"where does a claim live", which the refactor settles for every dispatcher.

## What goes wrong

`MergeResolver` marks a pull as fixing by adding its number to
`self._stale`, a plain `set[int]` on the front-end instance
(`source/nodes/MergeResolver/merge_resolver_app.py:167`, added at `876` after
`dispatch_to_connected_inputs` succeeds). The set decides three things:

- the row is disarmed (`_on_row_pressed` returns early, `786`; `send_ticket`
  returns `False`, `411`),
- the row pulses and counts as "fixing" (`551`, `652`, `771-780`),
- `LIST_TICKETS` reports `fixing: "1"` (`403`).

The only places the set shrinks are `_sync_rows`, when GitHub no longer lists
the pull as conflicting or unscored (`382`), and `_clear_board`, when the Git
cable moves or drops (`354`). Nothing reads `CLOUDFINISHED`, `CLOUDRUN`,
`REMOTERUN`, or the WORK hash. The README states the intent: the mark drops
"when GitHub scores the pull mergeable, or when the pull is gone".

Two failures follow from that:

1. **Stuck after a failed agent.** The factory publishes `CLOUDFINISHED` for a
   fix that really failed (`source/nodes/CursorCloudFactory/CloudFactoryManager/manager.py:15-19`),
   but the pull stays conflicting on GitHub, so `_sync_rows` keeps it in
   `_stale` forever. The row shows "an agent is fixing this" and cannot be
   pressed, with no agent running. Recovery is moving the Git cable or
   restarting the canvas.
2. **Lost on restart or cable change.** `_stale` is rebuilt empty at startup,
   and `_clear_board` empties it when the Git cable changes. The next poll
   shows the same conflicting pull as armed while the first agent is still
   running, so a click dispatches a second agent at the same branch (two
   agents, two PRs, or two pushes to one head branch).

## Trigger

1. Press a conflicting row, then let the agent fail (bad prompt, quota, a
   branch it cannot push). The row never re-arms.
2. Press a conflicting row, then restart the canvas (or re-cable Git to the
   same repo through another URL and back) while the agent runs, then press
   the row again after the next poll.

## Evidence

The lines above. `grep` for `CLOUDFINISHED` in `source/nodes/MergeResolver`
returns nothing. The comparable dispatcher already does the right thing:
`TicketDispatcher._issue_claims`
(`source/nodes/TicketDispatcher/ticket_dispatcher_app.py:210-`) derives
claims from the registry the factories keep (WORK hashes, `CLOUDRUN:*`,
`REMOTERUN:*`, plus an in-process set for orders this process just sent), so a
restart keeps its claims and a failed order is shown as failed and offered
again.

## Impact

A merge-conflict queue that cannot recover from a failed agent without a
restart, and that can double-dispatch after one. Both cost money (cloud agent
runs) and leave duplicate branches or pull requests.

## Direction for the refactor

Derive "fixing" from live runs, not a local set. MergeResolver already stamps
`issue` (the PR number) and the repo into the contract it dispatches
(`merge_resolver_app.py:822-831`), and the factory keeps both on the run hash
(`CloudFactoryManager/manager.py` `_ticket_wire`). Reuse the claim logic from
`TicketDispatcher._issue_claims` (ideally lifted into `samdesk_contracts` so
both nodes share it) keyed on `(owner/repo, PR number)`:

- a live `CLOUDRUN` / `REMOTERUN` or a pending WORK hash for that pull: fixing;
- a newest order that settled in error: show it failed and re-arm the row;
- cancelled or none: armed.

Keep the in-process set only as the bridge for the moment between a click and
the first WORK hash appearing. Add tests for: restart with a running agent
(row stays fixing), failed agent (row re-arms), Git cable move (claims for the
other repo are not shown).
