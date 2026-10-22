# House cleaning nodes

Task note, not a function card.

**Issue.** The catalog still carried demo nodes (oscillator, chroma, stage), the agent and squad prototypes, and PR Manager. AutoIntegrate's package name did not match the title it already paints (`MERGEMANAGER`). The engine package lived at `source/samdesk_engine/` while Canvas and Contracts use a `SamDesk-` directory, and the node tree was `source/Nodes/`.

**Change.**

- Removed `nodes/Demo`, `nodes/Agent` (agent and squad), and `nodes/PRManager`, plus the tests and graphs that only hosted them (`Graphs/crew.json`, `Graphs/squad_research.json`). The Graph menu no longer offers "Rewire demo patch".
- Renamed AutoIntegrate to MergeManager. The folder is `nodes/MergeManager`, the catalog id is `merge_manager`, and the modules are `merge_manager_app` / `merge_manager_node`. The title stays `MERGEMANAGER`. Saved graphs `game.json` and `mega_cloud.json` use the new id. `default.json` no longer drops a PR Manager.
- Moved the engine package to `source/SamDesk-Engine/samdesk_engine/`. Imports stay `samdesk_engine`. `apply_import_path()` and `run_canvas.py` put `SamDesk-Engine/` on `sys.path`.
- Renamed `source/Nodes/` to `source/nodes/`. `nodes_root()` reads that directory.

Pulse stays. It is a timer, not one of the demo-package nodes.

`AGENTS.md`, `README.md`, `docs/humans/HUMANS.md`, and `docs/robots/ROBOTS.md` were not edited. They still name the removed nodes and the old folders.
