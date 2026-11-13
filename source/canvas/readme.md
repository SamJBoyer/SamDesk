SamDesk canvas: the operator app. `samdesk_canvas` is the package;
`python -m samdesk_canvas` (from `source/`, with the core package directories
on the path, as `source/run_canvas.py` and the container entrypoint arrange)
opens it. `samdesk_canvas.main` is the composition root: file explorer (top),
catalog (left), board (center), Supervisor panel (right), status strip
(bottom), all docked on the SamDesk Engine (`source/engine/samdesk_engine`).

**Supervisor is built in.** On launch the engine starts the Supervisor process
through `samdesk_contracts.ensure_supervisor_running()` (`python -m
samdesk_supervisor`, a separate package in `source/supervisor/`). Its operator
UI is the right panel, `samdesk_canvas.panels.supervisor.SupervisorPanel`.
Managed BE logs land under the worktree's `output/logs/{session}/{endpoint}.md`
(read `output/logs/CURRENT`).

The operator image installs repo `requirements.txt` into `/opt/samdesk` and
bind-mounts the worktree. The operator runs `python tools/scripts/up.py` from
the worktree root. See [`docs/robots/ROBOTS.md`](../../docs/robots/ROBOTS.md)
(Containers) and, for the node protocol (`SamDesk.nodes` / `FeSpec` / `BeSpec`),
the same file.

Package layout and canvas chrome: [`docs/canvas.md`](docs/canvas.md). Visual
language: [`docs/policies/node-style.md`](../../docs/policies/node-style.md).
Graphs live under the worktree's `graphs/` (default `default.json`).
