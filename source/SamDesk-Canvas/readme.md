SamDesk canvas — Dear PyGui whiteboard host for SamDesk FE tools, running as
panels on the SamDesk Engine (`SamDesk-Engine/`). `main.py` is the
composition root: file explorer (top), catalog (left), canvas (center),
Supervisor (right), status strip (bottom).

**Supervisor is built-in:** on launch the engine starts the Supervisor BE via
`samdesk_contracts.ensure_supervisor_running()` (`python -m supervisor` from
this package). The operator UI is the right panel
(`supervisor.panel.SupervisorPanel`), docked like the Catalog and
collapsible the same way — Nodes and Logs tabs, not a Catalog / `SamDesk.nodes`
entry. Managed BE logs land under worktree `output/logs/{session}/{endpoint}.md`
(read `output/logs/CURRENT`).

The operator image installs repo `requirements.txt` into `/opt/samdesk` and
bind-mounts the worktree. Operator run is `python tools/scripts/up.py` from the
worktree root — see [`docs/robots/ROBOTS.md`](../../docs/robots/ROBOTS.md) (Containers).

See [`docs/robots/ROBOTS.md`](../../docs/robots/ROBOTS.md) for the node protocol
(`SamDesk.nodes` / `FeSpec` / `BeSpec` / graph hosting).
Package layout, DPG chrome, and visual language: [`docs/canvas.md`](docs/canvas.md), [`docs/STYLE.md`](docs/STYLE.md).
Shared importable APIs live in the `samdesk-contracts` package (`SamDesk-Contracts/`).
Supervisor Redis packages: [`SamDesk-Contracts/redis/supervisor.md`](../SamDesk-Contracts/redis/supervisor.md).
Graphs live under `Graphs/` (default `default.json`); the graph bar loads any `.json`.
