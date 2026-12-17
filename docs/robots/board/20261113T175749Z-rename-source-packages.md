# Rename canvas, contracts, and engine

## Issue

The three source packages were still named `SamDesk-Canvas`, `SamDesk-Contracts`, and `SamDesk-Engine`. Path resolution, `PYTHONPATH`, compose, and the docs all used those directory names.

## Change

Moved the directories and updated every live reference:

- `source/SamDesk-Canvas` → `source/canvas`
- `source/SamDesk-Contracts` → `source/contracts`
- `source/SamDesk-Engine` → `source/engine`

Import packages stay `samdesk_contracts` and `samdesk_engine`. Pip project names stay `samdesk-canvas` and `samdesk-contracts`. The compose image and container stay `samdesk-canvas`. `SAMDESK_CANVAS_ROOT` now defaults to `source/canvas`. `resolve_canvas_root()` treats a cwd named `canvas` (with `supervisor/` and `main.py`) as the canvas root, and the contracts sibling fallback is `source/canvas`.

Docs, `AGENTS.md`, and the root `README.md` use the new directory names. [Update repo root docs](d1e837ae-2b0c-4885-b54c-d2a9ca30ecb7) and [Update docs tree paths](56ea6c85-385f-4db3-a5d7-08aea38ae9a3) did that pass. Historical files under `output/logs/` and `output/Traces/` were left as written.

## Notes

`source/canvas/engine/` is the canvas board package. `source/engine/samdesk_engine/` is the Dear PyGui host. They are different trees. `tests/test_canvas_root.py`, `tests/test_log_session.py`, `tests/test_docker_stack.py`, `tests/test_secret_policy.py`, and `tests/test_ingress.py` passed after the move.
