# Node style policy

## Issue

Every node package duplicated the same long `AGENTS.md` (copied from `.cursor/skills/setup-node/AGENTS.md`). Visual/layout rules lived separately in `STYLE.md`, and nothing linked them for agents scaffolding nodes.

## Change

- Added `docs/policies/node-style.md`: merges the setup-node `AGENTS.md` content (purpose, API, GUI, canvas rules) with actionable node UI style (`samdesk_contracts.layout`, pre-ship checklist, token/status rules). Points at `source/SamDesk-Canvas/docs/STYLE.md` for the full visual language.
- Listed the policy in `docs/policies/docstruct.md`.
- Replaced all `source/Nodes/*/AGENTS.md` files with a one-line pointer to the policy.
- Updated `.cursor/skills/setup-node/AGENTS.md` and `SKILL.md` to reference the policy instead of verbatim-copying the old boilerplate.

## Notes

Root `AGENTS.md` is unchanged (agents must not edit it). Consider a human-added line there pointing agents at `node-style.md` when working under `source/Nodes/`.

The canonical node guideline source was `.cursor/skills/setup-node/AGENTS.md`, not repo-root `AGENTS.md` (repo orientation / DOCSTRUCT).
