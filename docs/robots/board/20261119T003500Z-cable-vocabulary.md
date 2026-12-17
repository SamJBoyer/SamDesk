# Cable vocabulary: WHATWHY → WORK_ORDER, WHERE → TASK

## Issue

Part of #413, wave 1. The cable that TicketDispatcher, MergeResolver, and TestDispatcher send to WorkStage was kind `whatwhy`. The cable WorkStage sends to a factory, and that Switch routes, was kind `where`, and the docs called that package a WORK_ORDER. A work order should be described as REPO + TARGET + COMMAND, and the factory cable should be the TASK.

## Change

- Kind `whatwhy` is `work_order`. Kind `where` is `task`. Pin names follow: WorkStage's input is `work_order` and its output is `task`; Switch's input is `task` (outputs stay `upper` and `lower`, kind `task`); factory sinks are `task`.
- Three string kinds, `repo`, `target`, and `command`, match `model` and `gh`: a source broadcasts a string and every cabled sink reads the latest value. Accents are `REPO` (`#30C4B0`), `TARGET` (`#C4D648`), and `COMMAND` (`#849CFF`) in `samdesk_contracts.chrome`. Pin shape is a hollow square. Helpers: `connected_repo` / `broadcast_repo`, and the same pair for `target` and `command`. Unconnected sinks return `None`. Each new kind connects only to itself.
- `work_order` and `task` stay on the WORK accent (hollow circle). They are addressing cables. GH is unchanged.
- Saved graphs still load. A pin or kind `whatwhy` seats on `work_order`; `where` seats on `task`; `why` seats on `work_order`. Kind rewrite is in `graph_model._read_connection`. Pin-name seating is `_SEAT_ON` (canvas) and `_SEATS_ON` (MCP dirty check). `tests/test_graph_bar.py` loads a graph that still says `whatwhy` and `where`.
- Redis is unchanged: `WORK:<id>`, `WORK:<sink_id>`, and the hash field `where`. Shipped files under `graphs/` still store the old pin names and kinds; load rewrites them.

## Notes

Historical board cards still say `whatwhy`. They record the name that was current when they were written. `docs/humans/HUMANS.md` was not edited.

A full `pytest` run passed 1377 tests. Two supervisor timing tests (`test_canvas_log_stays_when_running_process_exits`, `test_send_starts_the_supervisor_on_a_worker`) timed out inside that long run and passed when run on their own. They do not touch cable kinds.
