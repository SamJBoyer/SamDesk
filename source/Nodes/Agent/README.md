# Agent / Squad

Two catalog entries in one package: `agent` is a single teammate on the board,
`squad` is a huddle of them folded into one node. Both are FE-only native-graph
nodes — a compact card with a bot face whose eyes track the cursor, a status
lamp, and a token counter, plus a WILDCARD sink and source for the comms edge.

## Prototype scope

This is the prototype from `Docs/journey.md` — "does a board of ten to fifteen
agent nodes read well, stay legible through wheel-zoom, and keep the charm at
node-body scale?" Everything behind the face is faked:

- No harness, no Redis, no backend process, no Bench import.
- A wake starts a run of 1.5–3.5 s. Tokens accrue at a few hundred per second.
- When a run ends the node emits once on its WILDCARD source, so a cable to the
  next agent's sink wakes it. One run in five ends asking for attention instead
  of going back to sleep; waking an agent in that state acknowledges it.
- The lamp is SIGNAL while working, GATE while asking for attention, MUTED
  asleep. Nothing here is red or green.
- `squad` shares one lifecycle across its faces. Descending into a squad's own
  graph is **not implemented**; a second graph file fakes the breadcrumb.

## Parameters

All five live in one `parameters.yaml` shared by both modules. `squad` ignores
none of them; `agent` ignores `SQUAD_SIZE`.

| Name | Meaning |
| --- | --- |
| `AGENT_NAME` | Display name of the agent or squad |
| `AGENT_LABEL` | Role chip: `OFFICER`, `STAFF`, `SPECIALIST`, `MACHINE BOT` |
| `AVATAR_SHAPE` | `circle`, `pebble`, `hex`, `wedge`, `tablet`, `teardrop`, `cloud`, `squircle`, `triangle` |
| `AVATAR_COLOR` | `violet`, `cyan`, `red`, `yellow`, `green`, `orange`, `blue`, `pink`, `teal`, `indigo` |
| `SQUAD_SIZE` | Squad only: faces in the huddle, clamped to 2–6 |

Parameters override the defaults one field at a time. With no `AGENT_NAME`, each
drop takes the next entry from a hardcoded roster, so dropping a dozen from the
Catalog yields a varied crew. With an `AGENT_NAME` and no avatar parameters the
look comes from a hash of the name, so the same name always looks the same.

## Dropping one

`agent` and `squad` are manifest rows in `pyproject.toml`. Restart the canvas
and drag `agent` (or `squad`) out of the Catalog. Click a face to wake it, or
cable a WILDCARD source into its sink. The API — `WAKE` and `STATUS` — is in
[`API.md`](API.md).
