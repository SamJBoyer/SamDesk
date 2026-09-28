MegaDesk canvas — Dear PyGui whiteboard host for MegaDesk FE tools, running as
panels on the MegaDesk Engine (`MegaDesk-Engine/`). `main.py` is the
composition root: file explorer (top), catalog (left), canvas (center),
Supervisor (right), status strip (bottom).

**Supervisor is built-in:** on launch the engine starts the Supervisor BE via
`megadesk_contracts.ensure_supervisor_running()` (`python -m supervisor` from
this package). The operator UI is the right panel
(`supervisor.panel.SupervisorPanel`), docked like the Catalog and
collapsible the same way — Nodes and Logs tabs, not a Catalog / `MegaDesk.nodes`
entry. Managed BE logs land under worktree `metrics/{session}/{endpoint}.md`
(read `metrics/CURRENT`).

The operator image installs repo `requirements.txt` into `/opt/megadesk` and
bind-mounts the worktree. Operator run is `python scripts/up.py` from the
worktree root — see [`Docs/container.md`](../Docs/container.md).

See [`Docs/node_protocol.md`](../Docs/node_protocol.md) for the node protocol
(`MegaDesk.nodes` / `FeSpec` / `BeSpec` / graph hosting).
Package layout, DPG chrome, and visual language: [`docs/canvas.md`](docs/canvas.md), [`docs/STYLE.md`](docs/STYLE.md).
Shared importable APIs live in the `megadesk-contracts` package (`MegaDesk-Contracts/`).
Supervisor Redis packages: [`MegaDesk-Contracts/redis/supervisor.md`](../MegaDesk-Contracts/redis/supervisor.md).
Graphs live under `Graphs/` (default `default.json`); the graph bar loads any `.json`.
