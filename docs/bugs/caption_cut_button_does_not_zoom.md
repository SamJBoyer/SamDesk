# Hosted node caption `cut` button does not zoom

Resolved: the per-node `cut` button was removed. Delete (and Backspace outside a text field) removes the selected nodes, so there is no button left to scale.

Found 2026-09-24 with `scripts/node_preview.py git --zoom 2`. The caption row's `cut` button was a fixed `width=36, height=18` and never registered for zoom, so at 2x the label clipped. `tests/test_node_layout.py` skips that caption row.
