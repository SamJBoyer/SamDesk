# Issue Selector: TicketDispatcher renamed, WHEN fires after a sent ticket

## Issue

Part of #431, wave 2. TicketDispatcher needed the name Issue Selector, and a ticket click needed an explicit WHEN output the way Pulse's tap fires WHEN. The stage that receives the order is TaskStage from wave 1. This wave runs alongside Work Stage and Branch Selector.

## Change

- Package `source/nodes/IssueSelector`, catalog name `IssueSelector`, title `ISSUE SELECTOR`. Modules are `issue_selector_app`, `issue_selector_node`, `issue_selector_actions`. The costume stays the orange gate (`01   gate`).
- `canonical_node_name` maps both `TicketDispatcher` and `work_dispatcher` to `IssueSelector`. A graph saved under either name loads as IssueSelector (`tests/test_legacy_aliases.py`). Shipped graphs under `graphs/` store `IssueSelector`.
- Pins stay REPO, TARGET, and WHEN in. The output ring stays WORK_ORDER / COMMAND / TARGET. WHEN out is the pin under the ring.
- A row press still follows the live mode. WHEN out fires once, after that output has been sent. A press that does not send does not fire: missing REPO, an unknown id, or a dispatch that does not land. A partial `WorkUndelivered` that did reach a sink still counts as sent, so WHEN fires.
- `SEND_TICKETS(tag_prefix, ticket_id)` replaces `SEND_TICKET` and is that same press. `LIST_TICKETS` is unchanged. `CHANGE_TARGET_LABEL` and `POLL_REMOTE` stay. #431 names only the first two calls; dropping the other two would break label switching and the WHEN-input poll.
- Modes, claims in WORK_ORDER only, and an empty ref without TARGET are unchanged.

## Notes

`docs/robots/ROBOTS.md` was not edited. Full pytest under Xvfb: 1431 passed, 1 skipped. Three tests failed in that long run and passed on their own: `test_registration_after_the_first_frame_still_ticks`, `test_canvas_log_stays_when_running_process_exits`, and `test_send_starts_the_supervisor_on_a_worker`. The last two are the same supervisor timing timeouts a long run has hit before. None of the three touch this node.
