# TicketDispatcher TARGET sink and three-mode output

## Issue

Part of #413, wave 3. TicketDispatcher still treated the branch as implied: a row press always published a WORK hash with no `ref`, and the factory then assumed a base. The cable multiplexer and the REPO/TARGET vocabulary were already in the tree. This wave is the node that uses them.

## Change

- A TARGET sink (`target.in`) reads `connected_target`. The output ring is `layout.cable_mux` with three positions, clockwise from the top: `work_order`, `command`, `target`. It replaces the single work-order pin. Clicking the ring steps and cuts cables on those pins. The live name is the `MUX` graph parameter.
- WORK_ORDER mode publishes the work hash. `ref` is the cabled TARGET. With no TARGET cable, `ref` is the repository's `default_branch` from the poll's repo read (`check_repo` keeps it on the result; `FakeGh.default_branch` supplies it in tests, default `main`). The hash does not write `dev`. COMMAND mode broadcasts `title`, a blank line, and the body on `command.out`. TARGET mode broadcasts `#<number>` on `target.out`. Those two presses do not claim the ticket and do not drop the row.
- A press with no REPO cable does nothing. The status line names the mode and what is missing (`TARGET mode · needs REPO`, `WORK_ORDER mode · default branch`, `WORK_ORDER mode · feature`). Poll and dispatch notes keep that prefix. A cable change rewrites the line only while it is still the mode explanation, so a GitHub error is not replaced by the resting line.
- `LIST_TICKETS`, `SEND_TICKET`, `CHANGE_TARGET_LABEL`, and `POLL_REMOTE` are unchanged as calls. `SEND_TICKET` follows the live mode. No new public call. An agent that must move the ring without a click would need something like `SET_OUTPUT(tag_prefix, mode)`; the ring and `MUX` are the control that shipped.

## Notes

The ring is `MUX` (112) tall, so it sits to the right of the label and the ticket well rather than inside a 22px header row. Output pin captions are hidden: on this wide node the words would sit on the left, away from the pins. The three edge pins are still `work_order.out`, `command.out`, and `target.out`.

`docs/robots/ROBOTS.md` was not edited. A full `pytest` run passed 1399 tests. The same two supervisor timing tests that time out inside a long run (`test_canvas_log_stays_when_running_process_exits`, `test_send_starts_the_supervisor_on_a_worker`) failed there and passed on their own. They do not touch this node.
