# MegaDesk-Canvas

Package-local notes. Discovery, `FeSpec` / `BeSpec`, hosted-shell contract, graph member fields, Supervisor streams, and logging are in [`Docs/node_protocol.md`](../../Docs/node_protocol.md). Install/run: [`readme.md`](../readme.md).

## Layout

```text
MegaDesk-Canvas/
  main.py                  # composition root: default_panels(), make_engine(), build_canvas(), main()
  panels/
    canvas.py              # center: CanvasPanel wraps the board (DisplayEngine)
    catalog.py             # left: category view — nodes, then modules (saved note groups)
    file_explorer.py       # top: brand + graph pick / save / save-as / capture / delete
    status.py              # bottom: status line (ENGINE:STATUS) + keymap
  engine/
    display_engine.py      # the board: Catalog drop, node_editor, cables, zoom, Delete, BE launch, graph files
    megadesk_member.py     # native dpg.node host around FeSpec.build
    graph_model.py         # Graphs/*.json load/save; members + connections; GraphError
    megadesk_registry.py   # in-process FE catalog
    theme.py / fonts.py / zoom.py / cables.py
    icons.py
  supervisor/              # Canvas-owned BE (`python -m supervisor`) + right panel (SupervisorPanel)
```

The viewport, menu bar, dock, frame loop, and Supervisor start-up belong to the MegaDesk Engine (`MegaDesk-Engine/megadesk_engine/`); this package supplies its panels. Panels talk over local pub/sub (`ENGINE:STATUS`, `CANVAS:SELECTED`, `CANVAS:GRAPH`) — see `Docs/ROBOTS.md` (MegaDesk Engine).

`build_canvas(model, …)` (boot an engine with the default panels) is the construction seam shared by `main()` and the integration harness. `main()` sets `MEGADESK_CANVAS_ROOT` and calls `engine.start_services()`: when `DEV_FLUSH_MODE` is explicitly on (`1` / `true` / `yes` / `on`, case-insensitive; default off) it FLUSHDB's Redis (`flush_live_redis`) so the new supervisor recreates consumer groups and hashes on a fresh database; then it starts Supervisor and attaches `canvas.md`. `main()` then loads the graph (empty board on `GraphError`) and calls `engine.run()`; on exit the canvas panel saves the graph and the engine resets `frame_pump`. Enable with `set DEV_FLUSH_MODE=1` (Windows) or `export DEV_FLUSH_MODE=1` before starting canvas — no GUI chrome. Flush failure is logged; canvas continues. `python -m supervisor` alone does not flush. Viewport size prefers the live X display (`xdpyinfo`), then `MEGADESK_SCREEN` / `MEGADESK_VIEWPORT_WIDTH` × `HEIGHT` (defaults 1280×800). `MEGADESK_FILL_DISPLAY=1` or `MEGADESK_VIEWPORT_DECORATED=0` drops OS chrome, pins the window at (0, 0), and sizes it to the framebuffer so Selkies has no letterbox (`maximize_viewport` is a no-op without a window manager). Visual language: [`docs/STYLE.md`](STYLE.md). Selkies stack: [`Docs/container.md`](../../Docs/container.md).

Boot opens the last graph recorded in `Graphs/CURRENT` when that file still points at a valid graph; otherwise `Graphs/default.json`. Switching or Save As updates the pointer.

## Chrome (DPG tags)

| Tag | Role |
| --- | --- |
| `engine_window` | Engine primary window (no title bar) |
| `engine_menu` | Menu bar; top-level menus `engine_menu::graph`, `engine_menu::view` |
| `graph_bar` | Top panel (`files`): brand, graph combo, save / capture / delete |
| `engine_row` | Horizontal row: Catalog + editor + Supervisor |
| `catalog_sidebar` | Left panel (`catalog`); collapsible |
| `catalog_sidebar::toggle` | `catalog` header — click to collapse / expand; stays visible as a rail |
| `catalog_sidebar::body` | Catalog category; drag payload type `MEGADESK_NODE`, key `megadesk:<name>` |
| `catalog_sidebar::list` | Scrolling category body |
| `catalog_sidebar::nodes` | Nodes section label (above modules) |
| `catalog_sidebar::modules` | Modules section label |
| `catalog_sidebar::module_list` | Saved module rows |
| `catalog_sidebar::module::<stem>` | Open that module |
| `catalog_sidebar::module_name` | Module name |
| `catalog_sidebar::module_notes` | Notes, one per line |
| `catalog_sidebar::module_save` | Save the module |
| `catalog_sidebar::module_open` | Notes of the module that was just opened |
| `graph_editor_host` | Center panel (`canvas`) wrapping the node editor |
| `graph_editor` | `dpg.node_editor` (link / delink callbacks; wheel zoom on the host) |
| `graph_ref_node` | Invisible probe node used to map screen mouse → editor-grid (drop / wheel zoom) |
| `supervisor_panel_window` | Right panel (`supervisor`); collapsible (not a Catalog entry) |
| `supervisor_panel_window::toggle` | `supervisor` header — click to collapse / expand; stays visible as a rail |
| `supervisor_panel_window::body` | Supervisor tab contents |
| `supervisor_panel_window::tabs` | nodes / logs tab bar |
| `bottom_bar` | Bottom panel (`status`) |
| `bottom_bar::status` | Status line; any panel sets it by publishing `ENGINE:STATUS` |
| `bottom_bar::keymap` | Keymap whisper |

Hosted FE tags: `megadesk::{member_id}` (the `dpg.node`) and `megadesk::{member_id}::content` (scrolling shell for productivity FEs). Native-graph demo FEs build pins on the node; `tag_prefix` is still the node tag. Pin tags: `megadesk::{member_id}::{name}.{role}`.
