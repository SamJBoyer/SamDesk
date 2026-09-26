<entry-point>

This project is named "MegaDesk".

MegaDesk is a Dear PyGui program for building custom agentic workflows. Its base is the **MegaDesk Engine**, which hosts five panels. The center panel is a canvas that manages modular front-end and back-end nodes. MegaDesk runs inside a Docker container and streams its UI to a web browser using Selkies.

</entry-point>
<architecture>

MegaDesk is built in layers, deepest first:

1. **Contracts** (`MegaDesk-Contracts/`): the shapes every layer agrees on — the `Panel` base class and slot names, local pub/sub, `frame_pump`, node specs, Redis contracts.
2. **Engine** (`MegaDesk-Engine/megadesk_engine/`): the base of the program. It owns the viewport, menu bar and dock; the frame loop (frame ticks, `frame_pump` drainage, pub/sub delivery); input routing; panel identity; and starting the Supervisor. The engine is generic: it never imports a panel, the canvas, or a node.
3. **Panels**: the units of UI the engine hosts, one per slot. `MegaDesk-Canvas/main.py` is the composition root that decides which panel goes in which slot.
4. **Nodes** (`Nodes/`): front-ends hosted on the canvas (center panel); back-ends launched by the Supervisor.

The five panels:

| Term | Panel | `panel_id` | Code |
| --- | --- | --- | --- |
| top panel | file explorer (graph bar): pick, save, save as, capture, delete graphs | `files` | `MegaDesk-Canvas/panels/file_explorer.py` |
| left panel | catalog: node palette dragged onto the canvas; collapsible | `catalog` | `MegaDesk-Canvas/panels/catalog.py` |
| center panel | canvas: node editor that hosts nodes and cables | `canvas` | `MegaDesk-Canvas/panels/canvas.py` |
| right panel | supervisor: Nodes / Logs tabs for running back-ends; collapsible | `supervisor` | `MegaDesk-Canvas/supervisor/panel.py` |
| bottom (down) panel | status strip: status line and keymap | `status` | `MegaDesk-Canvas/panels/status.py` |

How things talk:
- Panel ↔ panel, and front-end ↔ front-end inside the process: local pub/sub (`megadesk_contracts.pubsub`). A message is a channel name plus a dict of string fields, shaped like a Redis message, delivered once per frame on the UI thread. Channels today: `ENGINE:STATUS`, `CANVAS:SELECTED`, `CANVAS:GRAPH`.
- Front-end ↔ back-end: Redis.

Engine-level connections and multiple canvases / center tabs are planned, not implemented. Cables live in the canvas panel.

</architecture>
<levels>

Before implementing something, decide which level it belongs to. A deeper level affects everything above it, so the bar rises the deeper you go.

- **Engine** only when all of these hold: it is about running the GUI (window, frames, layout, menus, input), messaging or identity between panels, or a process-wide service; any panel could need it; and it would still make sense if the center panel were not a canvas. If it names a specific panel, node, graph, or canvas idea, it is not engine code.
- **Contracts** when two layers must agree on a shape: a pub/sub channel and its fields, a `Panel` hook, a node spec. A new channel is a contract — add it to `megadesk_contracts/pubsub.py`.
- **Composition root** (`MegaDesk-Canvas/main.py`) for which panels exist, which slot each takes, and start-up order.
- **Panel** for one surface's UI and behaviour: graph files, the catalog, editing the board, Supervisor tabs, the status line.
- **Node** for a single tool on the canvas.

When unsure, implement at the higher level first and move it down only when a second panel needs it. If a change would make the engine import a panel or node, it belongs higher. Ask the user before giving the engine a new responsibility, or when the right level is still unclear. After an engine or contract change, run the full suite (see TESTING.md) and update the MegaDesk Engine section of `Docs/ROBOTS.md`.

</levels>
<files>

Obey the docs' rules:

Docs/ROBOTS.md explains how to programmatically use current functionality. Update it with new functions and revisions to old functions. It is solely up to the agent's discretion how to manage this document.
Docs/HUMANS.md is a human-oriented explanation. Read-only for agents.
Docs/Bugs: place bugs you notice here.

AGENTS.md: you're not allowed to edit this unless explicitly given permission.
README.md contains information from both ROBOTS and HUMANS. Don't edit this.
TESTING.md contains the testing policy. Read it before testing.

Overview of code implementation:
- MegaDesk-Engine: the engine package (`megadesk_engine`) — `Engine`, the dock layout, viewport sizing, and services. Generic; see the layers above.
- MegaDesk-Canvas: the canvas-side panels (`panels/`, `supervisor/`), the board they wrap (`engine/display_engine.py`, graph model, cables), the Supervisor back-end (`python -m supervisor`), and `main.py`, the composition root and process entry.
- Nodes/: contains each node and its implementation. Read each node's README.md before editing. Some nodes are both front-end and back-end. Always make sure you are placing the content in the appropriate place. Nodes may be grouped in a subfolder when they are variants of one idea — `Nodes/Factory/` holds CloudFactory, `Nodes/HumanGates/` holds WorkDispatcher and AutoIntegrate, `Nodes/Demo/` is one package (`aether-demo`) with three catalog entries (pulse, chroma, stage) — but productivity nodes stay separate packages with their own entry points. Read `Nodes/Factory/README.md` before touching the factory.
- MegaDesk-Contracts: shared contracts between modules to ensure standardization. If a contract is modified or added, make sure it is reflected in MegaDesk-Contracts.
- tests: unit tests for all implementations.
- scripts: helper scripts.
</files>

<logging>

**Logs/** is the worktree-root session transcript folder. Read `Logs/CURRENT` (JSON pointer), then that timestamp folder. One `{node}.md` per node per Supervisor generation. Opening the canvas does not rotate or move these files — see `Docs/node_protocol.md` (Logging standard).

</logging>
