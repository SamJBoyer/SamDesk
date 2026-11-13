Status (2026-11-13): resolved, as the body says. Verified: the caption row in `source/canvas/engine/samdesk_member.py:220-221` holds only the caption text, no `cut` button exists in `source/`, `tests/test_canvas_harness.py` asserts there is no `::close` item, and `tests/test_node_layout.py` has no caption skip.

# Hosted node caption `cut` button does not zoom

Resolved: the per-node `cut` button was removed. Delete (and Backspace outside a text field) removes the selected nodes, so there is no button left to scale.

Found 2026-09-24 with `scripts/node_preview.py git --zoom 2`. The caption row's `cut` button was a fixed `width=36, height=18` and never registered for zoom, so at 2x the label clipped. `tests/test_node_layout.py` skips that caption row.
