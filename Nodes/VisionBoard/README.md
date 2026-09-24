# VisionBoard

Colored stickies grouped into named frames, hosted on the graph so the intent behind the wiring sits next to the wiring. FE-only: no pins, no backend.

The pulsing lamp is the selection. `note` adds a sticky on that row's frame, `frame` adds a group, `hue` cycles the pulsing sticky, and `cut` removes the pulsing sticky or frame. A removed frame keeps its stickies.

`NOTES` and `CONTAINERS` are the graph parameters. An older spatial payload (sticky `x`/`y`, container rectangle) still loads: a sticky with no `frame` joins the last container that covered its center. The next capture writes `id`, `text`, `color`, and `frame`.

Public methods live in `vision_board_app` and take the hosted tag prefix. See `API.md`.
