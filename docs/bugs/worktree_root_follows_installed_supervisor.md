Status (2026-11-13): still open. `resolve_canvas_root()` (`source/contracts/samdesk_contracts/paths.py:24-52`) still tries `SAMDESK_CANVAS_ROOT`, then the working directory, then the imported `supervisor` package, and only then the contracts-sibling `canvas/`. Paths named below have moved (`metrics/CURRENT` is now `output/logs/CURRENT`; scripts are under `tools/scripts/`); the ordering problem is unchanged. Not checked: whether the `MEGADESK` conda env still has the stale editable install.

# Host tools can resolve another checkout as the worktree

Found 2026-09-26 running `scripts/secret_store.py` from the repo root with the
`MEGADESK` conda env.

`resolve_canvas_root()` (`samdesk_contracts/paths.py`) tries
`SAMDESK_CANVAS_ROOT`, then the working directory, then the imported
`supervisor` package. That conda env has `supervisor` installed from
`C:\Users\WORKER\Desktop\Ultimate\SamDesk`. A script run from the repo root
(not a canvas folder) therefore gets that checkout from
`resolve_worktree_root()`. It used it for `secrets.age` until the store
anchored on its own package location (`secret_store._own_worktree`).

Still affected: anything else on the host that calls `resolve_logs_root()` or
`resolve_worktree_root()` without `SAMDESK_CANVAS_ROOT` set. For example, it
would read that checkout's `metrics/CURRENT`. `canvas/main.py` sets the
variable itself, so the canvas is fine. Fix: prefer the checkout the imported
contracts come from over the installed `supervisor`. Otherwise, uninstall the
stale editable install from that env.
