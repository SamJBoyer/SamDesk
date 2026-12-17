# Lamps on tickets

## Issue

A ticket is a rich row in a scroll well. A lamp is allowed only when that ticket has a status. Selection is a highlight on the ticket body.

Issue Selector painted an orange lamp on every issue (`orange: waiting · red: failed`). Merge Resolver painted a lamp on every conflicting pull (`red: conflicting · blue: agent fixing · grey: no branch`). The Model queue used a lamp for the row that is the output.

Merge Resolver also kept a sent pull on the board, disarmed, until GitHub rescored it. The other ticket boards remove the ticket once it is sent.

## Change

- Issue Selector draws no lamp on a ticket that has no status. A ticket whose newest order failed still has a red lamp. The lamp tooltip is the reason (`could not start` or `run failed`). The hidden `ticket_fail_<id>` marker is unchanged.
- Model queue rows have no lamp. The output row binds `model::queue_selected` (`NODE_SELECTED` on the button). The other rows stay on `model::queue_row`.
- Merge Resolver rows have no lamp. A pull with no head branch stays visible and its button stays disabled. `SEND_TICKET` drops the row when the dispatch lands, including a partial `WorkUndelivered`. `_stale` still records the claim. `_sync_rows` seats `conflict_ids - _stale`, so a later poll, a restart, or a rescore (`mergeable` null) does not put the pull back while the fix is in hand and cannot send a second agent. A failed fix clears the claim and the ticket returns, reason in the row tooltip, still with no lamp. The status line still counts in-hand fixes (`Connected · 1 conflict · 1 fixing`, or `Connected · 1 fixing` when the board is otherwise clear).
- `LIST_TICKETS` no longer returns an in-hand pull with `fixing` `1`. That pull is absent. `fixing` is empty on every row the board shows. `SEND_TICKET` of an absent id returns false.

## Notes

Connection lamps (Issue Selector and Merge Resolver repo lights, and the lamps on other nodes) are not ticket lamps. Cursor Cloud Factory still lamps an order because that order has a status. Branch Selector still lamps mergeability because that is a status of the branch.

`docs/robots/ROBOTS.md` still says Merge Resolver row lamps (red / pulsing blue / grey) and that a dispatched pull stays on the board as fixing. It still describes Ticket Dispatcher / Issue Selector as showing a lamp on a failed ticket only in the failure sentence; it does not mention the orange waiting lamp, which is gone. Do not edit `ROBOTS.md` except on a synthesis task.

Row width: `PollBoard._fit_row_widths` still subtracts one lamp. Issue Selector and Merge Resolver override it. Issue Selector subtracts `LAMP` only for a failed ticket. Merge Resolver subtracts nothing, so the body fills the well.
