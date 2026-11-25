# Issue Selector tickets have no failure lamp

## Issue

The lamps-on-tickets change left a red lamp on an Issue Selector ticket whose newest order failed. That lamp was the old "red: failed" half of the waiting/failed legend. The row is the issue, not a run status, so the lamp did not say what it was for.

## Change

Issue Selector draws no lamp on any ticket. A failed run (`startup_error` or `error`) still comes back on the board. The button tooltip is the issue name plus the reason (`could not start` or `run failed`). The status line still counts them. The hidden `ticket_fail_<id>` marker is unchanged.

`PollBoard._fit_row_widths` still subtracts one lamp. Issue Selector's override now subtracts nothing, so the body fills the well.

## Notes

Merge Resolver and the Model queue are unchanged from the previous card. Connection lamps, Branch Selector mergeability lamps, and Cursor Cloud Factory order lamps are still not this change.

`docs/robots/ROBOTS.md` still describes a lamp on a failed Ticket Dispatcher ticket. Do not edit it except on a synthesis task.
