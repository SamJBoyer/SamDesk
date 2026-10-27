# setup-root-docstruct recheck

Task note, not a function card. Do not merge it into `ROBOTS.md`.

**Issue.** Re-ran the root layout and DOCSTRUCT setup on a checkout that already had both.

**Change.** No files were created, moved, or overwritten. `AGENTS.md` already has `# Root strategy` and `# DOCSTRUCT`, so it was left as-is. `docs/robots/ROBOTS.md`, `docs/humans/HUMANS.md`, and `docs/humans/ABSTRACTIONS.md` already hold project text. `docs/ontology/` has only `.gitkeep` (no `.rdf` or `.owl` to move). `output/` already has `.gitkeep`.

Left at the worktree root on purpose: `metrics/` (session logs via `resolve_logs_root`) and `Graphs/` (saved graphs; `resolve_worktree_root` owns `metrics/`, `graphs/`, and `docs/`). `source/SamDesk-Canvas/docs/` stays in the source tree. No destination conflicts.
