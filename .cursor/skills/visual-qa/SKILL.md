---
name: visual-qa
description: Capture the Selkies/SamDesk stream, score layout aesthetics, and iterate until the canvas fills the display; in node mode, render one node per state and zoom and check it against the node-style.md checklist. Use when fixing alignment, letterboxing, layout, visual QA, screenshots, the streamed canvas looks misaligned, or after changing any node front-end.
---

# Visual QA

Two modes. **Canvas mode** (below): after any change that affects what the stream looks like, capture a frame, look at it, and keep going until the report says aligned. **Node mode**: after changing any node front-end.

## Node mode

1. Render every state the node offers at both zooms:

```
docker compose exec canvas python scripts/node_preview.py <catalog-name>
```

   On a Linux host without the container: `xvfb-run -a python scripts/node_preview.py <catalog-name>`. Output is `preview/nodes/<name>_<state>_<zoom>.png` (default zooms 1.0 and 2.0).
2. Read every PNG with the image tool.
3. Walk the pre-ship checklist in `docs/policies/node-style.md` ("Building a node UI") against each image: nothing stretches past its content, no gap bigger than one row height, no truncated text, widths from the token set, padded header, clean 2x.
4. Run `pytest -m canvas tests/test_node_layout.py -k <catalog-name>`.
5. Fix with `samdesk_contracts.layout` (never `width=-1` or panel-width math), then re-render. Cap at 3 rounds of fixes; report what is still off.

A node with no `preview_fixtures` renders only `empty`. Add one next to the node's app (see `nodes/GhAccessNode/git_app.py`) so `one` / `many` / `long` get looked at too.

## Canvas mode

### Loop

1. Rebuild/restart if canvas or Docker files changed: `python scripts/up.py`
2. Capture:

```
python scripts/preview.py
```

3. Read `preview/preview.png` with the image tool. Also read `preview/preview.json`.
4. If `aligned` is true and the screenshot looks full-bleed, stop.
5. If it is not aligned, fix the layout (see below), then recapture. Cap at 3 captures.

Exit codes: `0` aligned, `1` scored but misaligned, `2` capture failed.

### Sources

`python scripts/preview.py` tries a headless Chromium screenshot of `http://127.0.0.1:8082` (Selkies, forced onto the websockets client so the frame is paintable), then falls back to an X11 grab inside `docker compose exec`.

```
python scripts/preview.py --source browser
python scripts/preview.py --source x11
python scripts/preview.py --from-png preview/preview.png
```

Host extras, once:

```
pip install playwright pillow
python -m playwright install chromium
```

`--from-png` also accepts JPEG/WebP when Pillow is installed (chat screenshots are often JPEG).

### What "aligned" means

The Xvfb root is true black. The canvas background is dark navy, not black. Black bars around the UI are letterboxing: the GLFW window is smaller than the display (there is no window manager, so `maximize_viewport()` does nothing).

Fix that in `SamDesk-Engine/samdesk_engine/display.py` / `SamDesk-Engine/samdesk_engine/engine.py` (the engine owns the viewport):
- Size the viewport to `xdpyinfo` / `SAMDESK_SCREEN`
- Undecorated, position `(0, 0)`
- Follow RandR when Selkies resizes the display

Other tells in the PNG:
- HUD (`SAMDESK`) clipped or missing → `TOP_CHROME`
- Status strip missing → `BOTTOM_CHROME`
- Completely black → stream never painted; do not treat as a layout win

Do not "fix" alignment by zooming the node graph. Fill the display first.
