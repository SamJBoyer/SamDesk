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
would read that checkout's `metrics/CURRENT`. `SamDesk-Canvas/main.py` sets the
variable itself, so the canvas is fine. Fix: prefer the checkout the imported
contracts come from over the installed `supervisor`. Otherwise, uninstall the
stale editable install from that env.
