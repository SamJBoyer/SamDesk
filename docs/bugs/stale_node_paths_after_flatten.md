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
