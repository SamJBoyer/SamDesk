# Sticky Note catalog node

## Issue

Operators wanted a single yellow sticky on the graph for structure notes and teammate comments, separate from the full VisionBoard.

## Change

Added `source/nodes/StickyNote/`: FE-only node (no model, no pins) with parameter `TEXT`. The face is a `W_XS` square drawlist; `sticky_note_text.fit_text` wraps text and steps the font down so content stays inside. Double-click opens an input field; edits commit `TEXT` to the viewed runner like VisionBoard. Costume and catalog icon reuse the VisionBoard gold sticky styling.

## Follow-ups

- `layout.png` was not added (VisionBoard also omits it). Add one if layout QA needs a wireframe.