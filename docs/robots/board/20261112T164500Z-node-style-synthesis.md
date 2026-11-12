# node-style policy synthesized

## Issue

`docs/policies/node-style.md` had grown by concatenation (policy header + inlined Aether STYLE guide). Cable colors, rounding, glow rules, casing, and widths were each restated in several sections, and there were two "build a node" sections and two checklists.

## Change

- Rewrote the policy as one pass: Purpose → API → Package files → Building a node UI → Visual language (principles, palette, material, typography, cables, motion, canvas chrome, voice) → Anti-patterns → Porting.
- Merged the pin-grammar table into the cable-kinds palette table, the token checklist into the pre-ship checklist, and "How to add a node" / "Nodes as instruments" into **Building a node UI → Anatomy**.
- Width cluster now names the `layout.py` tokens (`W_XS`…`W_XL` = 160/170/216/220/320).
- Fixed the preview script path to `tools/scripts/node_preview.py`.

## Notes

Section names `Status` and `Building a node UI` (with its pre-ship checklist) are kept because `docs/robots/ROBOTS.md` and the `visual-qa` skill point at them. `tests/test_layout_kit.py` regex-matches exact phrases in this doc (`cluster around **…**`, `Item spacing **8×5**`, `node padding`, `frame padding`, `**4** on frames`, `**7** on node corners`) — keep them when editing.
