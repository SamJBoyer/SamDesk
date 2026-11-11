# STYLE leftover merged into node-style policy

## Issue

`docs/policies/node-style.md` still pointed at external STYLE docs while the full Aether visual language lived in `docs/humans/leftovers/STYLE.md`.

## Change

- Inlined the complete leftover `STYLE.md` under the policy’s **Visual language** section (plus existing Purpose / API / GUI / package-file rules at the top).
- Deleted `docs/humans/leftovers/STYLE.md`.
- Pointed `tests/test_layout_kit.py`, `docs/robots/ROBOTS.md`, contract docstrings, `visual-qa` skill, and `docs/humans/features.md` at `docs/policies/node-style.md`.
- Fixed golden-node path to `source/Nodes/Git/git_app.py` in the Building a node UI section.

## Notes

`source/SamDesk-Canvas/docs/STYLE.md` remains a shorter SamDesk catalog costume cheat sheet; node agents should use the policy as the canonical style reference.
