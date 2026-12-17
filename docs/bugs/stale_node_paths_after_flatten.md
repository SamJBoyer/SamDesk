Status (2026-11-13): outdated. `Nodes/Factory/` and `Nodes/HumanGates/` no longer appear in `AGENTS.md` or `README.md`, and `Docs/container.md` and `Nodes/Factory/MachineFactory` are gone. The nodes were renamed since (`CursorCloudFactory`, `CursorRemoteFactory`, `TicketDispatcher`, `MergeResolver`, under `source/nodes/`), so the "live packages" below no longer exist under those names. Different stale references remain (human-owned files, not edited here): `README.md` lines 60-88 still name `CloudFactory`, `CloudRemote`, `WorkDispatcher` and link `source/nodes/CloudFactory/README.md` and similar paths that do not exist; `AGENTS.md` and `docs/policies/node-style.md` write `source/Nodes/` while the directory is `source/nodes/` (breaks on a case-sensitive filesystem); `.dockerignore` lines 8-9 use `Nodes/*/Floor/` and `Nodes/*/Scope/`; `source/docker/Dockerfile` line 7 mentions MachineFactory.

# Stale node paths after the flatten

PR 169 moved CloudFactory, CloudRemote, WorkDispatcher, and AutoIntegrate
to direct children of `Nodes/`. These files still name the deleted folders:

- `AGENTS.md` — `Nodes/Factory/` and `Nodes/HumanGates/`, and
  `Nodes/Factory/README.md` (agents are not allowed to edit this file)
- `README.md` — `Nodes/Factory/CloudFactory` and `Nodes/HumanGates/README.md`
  (agents are not allowed to edit this file)

The live packages are `Nodes/CloudFactory`, `Nodes/CloudRemote`,
`Nodes/WorkDispatcher`, and `Nodes/AutoIntegrate`.

Older leftovers, already stale before that move: `Docs/container.md`,
`.dockerignore`, and `.gitignore` still mention
`Nodes/Factory/MachineFactory`.
