# Freehand Command node (#431 wave 1)

## Issue

#431 asks for new nodes. Wave 1 adds Freehand Command: a front-end node where the operator types a prompt and commits it as a COMMAND. Typing must not broadcast, because downstream stages react to a COMMAND change.

## Change

- `source/nodes/FreehandCommand` is an FE-only COMMAND source. Title FREEHAND COMMAND, caption `17   command`, indigo costume (the STAGE pair, a dark cousin of the COMMAND cable). One multiline box (`W_XL` by `well_height(10)`). The COMMAND pin sits on the status row at the top of the body. Enter adds a line. Ctrl+Enter commits. `INSERT_PROMPT(tag_prefix, prompt) -> bool` replaces the text and commits; false when that tag is not hosted.
- The lamp and the word say whether the pin matches the box: `committed` (green when the prompt is non-empty, idle when both are empty) or `edited` (amber).
- The committed text is the graph parameter `PROMPT`. Load shows it and broadcasts it. An uncommitted edit is not saved.
- Costume in `samdesk_contracts.chrome`. Catalog registration is the package entry point. Import paths in `tests/conftest.py` and `tests/node_harness.py` include the package. The catalog lists in `test_action_parity` and `test_mcp_server` include the node. `tests/test_freehand_command.py` covers commit, typing, `INSERT_PROMPT`, and save/load. `tests/test_mcp_nodes.py` calls `INSERT_PROMPT` through `call_action`.

## Notes

`docs/robots/ROBOTS.md` was not edited.

A full `pytest` run passed 1416 tests and skipped 1. The same two supervisor timing tests that time out inside a long run (`test_canvas_log_stays_when_running_process_exits`, `test_send_starts_the_supervisor_on_a_worker`) failed there and passed on their own. They do not touch this node.

A single long line scrolls inside the field. The node does not insert line breaks into the prompt.
