# Hosted node caption `cut` button does not zoom

Found 2026-09-24 with `scripts/node_preview.py git --zoom 2`.

`MegaDeskMember.open_on_graph` (`MegaDesk-Canvas/engine/megadesk_member.py`)
adds the caption row's `cut` button at a fixed `width=36, height=18` and never
registers it for zoom. The node font scales with the graph, so at 2x the label
is 32px inside an 18px button and renders as a clipped sliver above the body.
Every hosted node shows it.

`tests/test_node_layout.py` skips the caption row (canvas chrome, not node
layout), so this is not caught there. Fix in the canvas: size the button from
`layout.ROW_H` and scale it in `DisplayEngine.apply_member_view`.
