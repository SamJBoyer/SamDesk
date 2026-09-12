# MegaDesk-Canvas

Package-local notes. Discovery, `FeSpec` / `BeSpec`, hosted-shell contract, graph member fields, Supervisor streams, and logging are in [`Docs/node_protocol.md`](../../Docs/node_protocol.md). Install/run: [`readme.md`](../readme.md).

## Layout

```text
MegaDesk-Canvas/
  main.py                  # viewport, build_canvas(), render loop
  engine/
    display_engine.py      # Catalog drop, node_editor, cables, zoom, Delete, BE launch
    megadesk_member.py     # native dpg.node host around FeSpec.build
    graph_model.py         # Graphs/*.json load/save; members + connections; GraphError
    graph_bar.py           # HUD: pick / save / save-as / capture / delete
    megadesk_registry.py   # in-process FE catalog
    theme.py / display.py / fonts.py / zoom.py / cables.py
    icons.py
  supervisor/              # Canvas-owned BE (`python -m supervisor`) + collapsible panel
```

`build_canvas(model, …)` is the construction seam shared by `main()` and the integration harness. `main()` sets `MEGADESK_CANVAS_ROOT`; unless `DEV_FLUSH_MODE` is explicitly off (`0` / `false` / `no` / `off`, case-insensitive; default on) it FLUSHDB's Redis (`flush_live_redis`) so the new supervisor recreates consumer groups and hashes on a fresh database; then starts Supervisor, loads the graph (empty board on `GraphError`), runs the loop, then `model.save()` and `frame_pump.reset()`. Disable with `set DEV_FLUSH_MODE=0` (Windows) or `export DEV_FLUSH_MODE=0` before starting canvas — no GUI chrome. Flush failure is logged; canvas continues. `python -m supervisor` alone does not flush. Viewport size prefers the live X display (`xdpyinfo`), then `MEGADESK_SCREEN` / `MEGADESK_VIEWPORT_WIDTH` × `HEIGHT` (defaults 1280×800). `MEGADESK_FILL_DISPLAY=1` or `MEGADESK_VIEWPORT_DECORATED=0` drops OS chrome, pins the window at (0, 0), and sizes it to the framebuffer so Selkies has no letterbox (`maximize_viewport` is a no-op without a window manager). Visual language: [`docs/STYLE.md`](STYLE.md). Selkies stack: [`Docs/container.md`](../../Docs/container.md).

Boot opens the last graph recorded in `Graphs/CURRENT` when that file still points at a valid graph; otherwise `Graphs/default.json`. Switching or Save As updates the pointer.

## Chrome (DPG tags)

| Tag | Role |
| --- | --- |
| `graph_window` | Primary window (no title bar) |
| `graph_bar` | HUD: brand, LIVE, graph combo, save / capture / delete |
| `canvas_body` | Horizontal row: Catalog + editor + Supervisor |
| `catalog_sidebar` | Left Catalog pane; collapsible |
| `catalog_sidebar::toggle` | `catalog` header — click to collapse / expand; stays visible as a rail |
| `catalog_sidebar::body` | Catalog palette; drag payload type `MEGADESK_NODE`, key `megadesk:<name>` |
| `graph_editor_host` | Center pane wrapping the node editor |
| `graph_editor` | `dpg.node_editor` (link / delink callbacks; wheel zoom on the host) |
| `graph_ref_node` | Invisible probe node used to map screen mouse → editor-grid (drop / wheel zoom) |
| `supervisor_panel_window` | Right Supervisor pane; collapsible (not a Catalog entry) |
| `supervisor_panel_window::toggle` | `supervisor` header — click to collapse / expand; stays visible as a rail |
| `supervisor_panel_window::body` | Supervisor tab contents |
| `supervisor_panel_window::tabs` | nodes / logs tab bar |
| `bottom_bar` | Status strip + keymap |

Hosted FE tags: `megadesk::{member_id}` (the `dpg.node`) and `megadesk::{member_id}::content` (scrolling shell for productivity FEs). Native-graph demo FEs build pins on the node; `tag_prefix` is still the node tag. Pin tags: `megadesk::{member_id}::{name}.{role}`.
