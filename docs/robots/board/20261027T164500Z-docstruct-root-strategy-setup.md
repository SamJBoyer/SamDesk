# DOCSTRUCT and root strategy setup

## Issue

User ran `/setup-docstruct` and `/setup_root` on SamDesk.

## Changes

- Added `docs/policies/docstruct.md` and `docs/policies/root-strategy.md` (canonical policy text).
- Replaced inlined `# Root strategy` and `# DOCSTRUCT` sections in root `AGENTS.md` with short references to those files; kept `## Existing notes` and project-specific blocks unchanged.
- Created stock `docs/humans/HUMANS.md` skeleton (no prior file at canonical path).
- Moved `docs/humans/leftovers/ABSTRACTIONS.md` → `docs/humans/ABSTRACTIONS.md`.
- Root layout folders `output/`, `source/`, `tools/`, `tests/` were already present.

## Left in place

- `docs/robots/ROBOTS.md` (project content; not overwritten).
- Other human docs under `docs/humans/leftovers/` and `docs/humans/design.md`.
- `docs/bugs/`, `docs/ontology/`, `docs/robots/board/` as they were.

## Notes for future agents

- `AGENTS.md` `<files>` still mentions legacy `Docs/` paths; actual layout is under `docs/` per DOCSTRUCT.
