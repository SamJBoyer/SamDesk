# setup-root-docstruct

**Issue.** Root layout and DOCSTRUCT were only partly in place. `output/` and `docs/ontology/` were missing, `AGENTS.md` had an older `# DOCSTRUCT` block and no `# Root strategy`, and `docs/org.md` plus `docs/misc/glossary.md` sat outside the human docs tree.

**Change.** Added `# Root strategy` from the current root template and upgraded `# DOCSTRUCT` to the current template. `## Existing notes` is unchanged. Created `output/` and `docs/ontology/` (each with `.gitkeep`). Moved `docs/org.md` to `docs/humans/org.md` and `docs/misc/glossary.md` to `docs/humans/glossary.md`, then removed empty `docs/misc/`.

`docs/robots/ROBOTS.md`, `docs/humans/HUMANS.md`, and `docs/humans/ABSTRACTIONS.md` already have project text, so they were not replaced with the skeleton. `metrics/` and `graphs/` stay at the root. `source/SamDesk-Canvas/docs/` was left in the source tree.
