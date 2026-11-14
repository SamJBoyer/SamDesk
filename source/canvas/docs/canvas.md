# canvas

Package-local notes. Discovery, `FeSpec` / `BeSpec`, hosted-shell contract, graph member fields, Supervisor streams, and logging are in [`docs/robots/ROBOTS.md`](../../../docs/robots/ROBOTS.md). Install/run: [`readme.md`](../readme.md).

## Layout

```text
source/
  contracts/samdesk_contracts/   # no display: specs, wire formats, discovery, paths, Supervisor client
  ui/samdesk_ui/                 # Dear PyGui kit for nodes and panels: layout, cables, frame_pump, panel, node_select
  engine/samdesk_engine/         # Engine: context, dock, frame loop, services
    supervisor/                  # Supervisor subsystem: own threads, no Dear PyGui; BEs are child processes
  canvas/samdesk_canvas/
    main.py                      # composition root: default_panels(), make_engine(), build_canvas(), main()
    __main__.py                  # python -m samdesk_canvas
    panels/
      canvas.py                  # center: CanvasPanel wraps the board (DisplayEngine)
      catalog.py                 # left: FE palette (drag onto the board)
      file_explorer.py           # top: brand + graph pick / save / save-as / capture / delete
      status.py                  # bottom: status line (ENGINE:STATUS) + keymap
      supervisor.py              # right: SupervisorPanel (Nodes / Logs tabs)
    board/
      display_engine.py          # the board: Catalog drop, node_editor, cables, zoom, Delete, BE launch, graph files
      samdesk_member.py          # native dpg.node host around FeSpec.build
      graph_model.py             # graphs/*.json load/save; members + connections; GraphError
      samdesk_registry.py        # in-process FE catalog
      theme.py / fonts.py / zoom.py / cables.py / icons.py / modules.py
    testing/                     # CanvasHarness, NodeDriver, fakes: the integration harness
```

Import rules (`tests/test_package_boundaries.py`): contracts imports no other
samdesk package and no Dear PyGui; ui imports contracts; the engine imports
contracts and ui; `samdesk_engine.supervisor` imports contracts and itself
only (no Dear PyGui, ui, or canvas); nodes import contracts and ui, never the
canvas or engine.

The viewport, menu bar, dock, frame loop, and Supervisor start-up belong to the SamDesk Engine (`engine/samdesk_engine/`); this package supplies its panels. Panels talk over local pub/sub (`ENGINE:STATUS`, `CANVAS:SELECTED`, `CANVAS:GRAPH`) — see `docs/robots/ROBOTS.md` (SamDesk Engine).

`build_canvas(model, …)` (boot an engine with the default panels) is the construction seam shared by `main()` and the integration harness. `main()` sets `SAMDESK_SOURCE_ROOT` and calls `engine.start_services()`: when `DEV_FLUSH_MODE` is explicitly on (`1` / `true` / `yes` / `on`, case-insensitive; default off) it FLUSHDB's Redis (`flush_live_redis`) so the Supervisor creates its consumer groups and hashes on a fresh database. Before that it begins this Engine's log session (`canvas.md`, `supervisor.md`); after it, it starts the in-process Supervisor, which does not block the first frame. `main()` then loads the graph (empty board on `GraphError`) and calls `engine.run()`; on exit the canvas panel saves the graph and the engine resets `frame_pump`. Enable with `set DEV_FLUSH_MODE=1` (Windows) or `export DEV_FLUSH_MODE=1` before starting canvas — no GUI chrome. Flush failure is logged; canvas continues. Starting the Supervisor alone does not flush. Closing the canvas stops the Supervisor and every back-end it launched. Viewport size prefers the live X display (`xdpyinfo`), then `SAMDESK_SCREEN` / `SAMDESK_VIEWPORT_WIDTH` × `HEIGHT` (defaults 1280×800). `SAMDESK_FILL_DISPLAY=1` or `SAMDESK_VIEWPORT_DECORATED=0` drops OS chrome, pins the window at (0, 0), and sizes it to the framebuffer so Selkies has no letterbox (`maximize_viewport` is a no-op without a window manager). Visual language: [`docs/policies/node-style.md`](../../../docs/policies/node-style.md).

Boot opens the last graph recorded in `graphs/CURRENT` when that file still points at a valid graph; otherwise `graphs/default.json`. Switching or Save As updates the pointer.

## Chrome (DPG tags)

| Tag | Role |
| --- | --- |
| `engine_window` | Engine primary window (no title bar) |
| `engine_menu` | Menu bar; top-level menus `engine_menu::graph`, `engine_menu::view` |
| `graph_bar` | Top panel (`files`): brand, graph combo, save / capture / delete |
| `engine_row` | Horizontal row: Catalog + editor + Supervisor |
| `catalog_sidebar` | Left panel (`catalog`); collapsible |
| `catalog_sidebar::toggle` | `catalog` header — click to collapse / expand; stays visible as a rail |
| `catalog_sidebar::body` | Catalog palette; drag payload type `SAMDESK_NODE`, key `samdesk:<name>` |
| `graph_editor_host` | Center panel (`canvas`) wrapping the node editor |
| `graph_editor` | `dpg.node_editor` (link / delink callbacks; wheel zoom on the host) |
| `graph_ref_node` | Probe node for screen mouse → editor-grid (drop / wheel zoom). Hidden while any other node is shown so the minimap does not stroke its empty title |
| `supervisor_panel_window` | Right panel (`supervisor`); collapsible (not a Catalog entry) |
| `supervisor_panel_window::toggle` | `supervisor` header — click to collapse / expand; stays visible as a rail |
| `supervisor_panel_window::body` | Supervisor tab contents |
| `supervisor_panel_window::tabs` | nodes / logs tab bar |
| `bottom_bar` | Bottom panel (`status`) |
| `bottom_bar::status` | Status line; any panel sets it by publishing `ENGINE:STATUS` |
| `bottom_bar::keymap` | Keymap whisper |

Hosted FE tags: `samdesk::{member_id}` (the `dpg.node`) and `samdesk::{member_id}::content` (scrolling shell for productivity FEs). Native-graph demo FEs build pins on the node; `tag_prefix` is still the node tag. Pin tags: `samdesk::{member_id}::{name}.{role}`.
