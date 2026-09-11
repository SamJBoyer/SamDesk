---
name: visual-qa
description: Capture the Selkies/MegaDesk stream, score layout aesthetics, and iterate until the canvas fills the display. Use when fixing alignment, letterboxing, layout, visual QA, screenshots, or the streamed canvas looks misaligned.
---

# Visual QA

After any change that affects what the stream looks like, capture a frame, look at it, and keep going until the report says aligned.

## Loop

1. Rebuild/restart if canvas or Docker files changed: `python scripts/up.py`
2. Capture:

```
python scripts/preview.py
```

3. Read `preview/preview.png` with the image tool. Also read `preview/preview.json`.
4. If `aligned` is true and the screenshot looks full-bleed, stop.
5. If it is not aligned, fix the layout (see below), then recapture. Cap at 3 captures.

Exit codes: `0` aligned, `1` scored but misaligned, `2` capture failed.

## Sources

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

## What "aligned" means

The Xvfb root is true black. The canvas background is dark navy, not black. Black bars around the UI are letterboxing: the GLFW window is smaller than the display (there is no window manager, so `maximize_viewport()` does nothing).

Fix that in `MegaDesk-Canvas/engine/display.py` / `MegaDesk-Canvas/main.py`:
- Size the viewport to `xdpyinfo` / `MEGADESK_SCREEN`
- Undecorated, position `(0, 0)`
- Follow RandR when Selkies resizes the display

Other tells in the PNG:
- HUD (`MEGADESK`, LIVE) clipped or missing → `TOP_CHROME`
- Status strip missing → `BOTTOM_CHROME`
- Completely black → stream never painted; do not treat as a layout win

Do not "fix" alignment by zooming the node graph. Fill the display first.
