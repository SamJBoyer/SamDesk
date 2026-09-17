# Journey — what we are building and in what order

This folds `Docs/megadesk.md`, `Docs/grok_bot.md`, `gb_yoink.md`, `temp_actions.md`,
`Suggestions/discover_suggestions.md`, `Suggestions/distribution.md`, `FleetRunner/AGENTS.md`,
and `FleetRunner/Bench/README.md` into one decision record. Those files stay as source
material; this one is what you act on.

## The product in one sentence

A Dear PyGui graph canvas that is the deterministic control surface for a fleet of
persistent agents — a **companion** to Grok Bot, not a replacement for it.

Grok Bot keeps being the chat front door on desktop and phone. It stays good at what it
is good at: a pleasant, synced, human-centric place to talk to a named teammate. What we
take off it is the orchestration it stumbles through, and the control it structurally
cannot give you.

## Where the two repos actually sit

They are not two products. They are one product split across the agent lifecycle, plus a
third piece neither has built.

**MegaDesk is the runtime and control surface.** It already runs a fleet: `WorkDispatcher`
finds labeled issues and publishes `CLOUDORDER` over Redis, `CloudFactory` launches a
Cursor cloud agent, the PR returns through merge-check, and `PRManager` or `AutoIntegrate`
gates it. That is a working agent pipeline with human approval, a process supervisor,
durable logs, and typed cables. The agents are just ephemeral, single-purpose, and
coding-only.

**FleetRunner is the identity and audit surface.** `Bench/mint_agent.py` treats an agent as
a versioned data file with a fixed field order — `JOB` / `HOW` / `ANTI-JOB` written per
bot, and `COMPUTER_ACCESS` / `COMMUNICATION` / `VOICE` / `WAKE` pulled from a shared preset
library — then measures drift as a character delta against the last snapshot. The snapshot,
token, and traffic scripts audit a running fleet. It has no runtime; it emits JSON you
paste into Grok Bot.

**The missing middle is the harness.** A per-agent process with a Redis pub/sub inbox, a
message bank, a trace and token log, and pause / alter / stop. Described in
`Docs/grok_bot.md`, built nowhere.

The join is that **an agent is a node**. A Bench recipe is a node's `parameters`. The
harness is its `BeSpec`. The persona editor is its `InspectSpec`. A cable between two
agents is their permission to talk. A graph file is a fleet snapshot. The merger is small
because MegaDesk's node protocol is already the right shape for a persistent agent — it
has simply never hosted one.

## Decisions

These are settled. Revisit only with a reason.

**D1 — Companion, not replacement.** Grok Bot stays the chat front door and calls our
endpoints. We do not build a chat UI, a routines scheduler, or a mobile client.

**D2 — The aesthetic is lifted anyway.** Grok Bot's look is the best thing about it.
Cute, customizable bot bodies with eyes that track the cursor, pulsing lamps, soft
rounded nodes. This is a shared aesthetic between two products, not evidence that we are
rebuilding it.

**D3 — An agent is a node.** No parallel agent subsystem. Agents are discovered, hosted,
supervised, logged, and persisted by the machinery that already exists.

**D4 — No nested sub-canvas. A group is a Squad node plus descend.** A squad is one
compact node on the board whose pins are the group's boundary ports; double-clicking
descends into that squad's own graph with a breadcrumb back. See "Why not a sub-canvas"
below — this one has hard technical grounds.

**D5 — Agent edges are permission, not data.** Existing cables deliver a value; a `git`
pin pushes a URL to every cabled sink. An agent edge means *A may publish to B*. Same
cable machinery, new pin kind. This is the entire answer to Grok Bot's
everyone-talks-to-everyone problem. Note `PIN_KINDS` already contains `wildcard`,
documented as "a trigger, not a new accent" — which matches the wildcard input/output
connections described in `Docs/grok_bot.md`. That contract may be half-built already.

**D6 — One host type. Dense UI lives in the inspector.** Every graph member is the
compact native node at a fixed spec size, scaled by canvas zoom. Ticket columns, PR
tables, run monitors, transcripts, and persona editors move to a pinned inspector panel
driven by selection. `native_graph` becomes the default and then the only host.

**D7 — The catalog is the tree.** Filesystem discovery of `Nodes/**/<name>_node.py` in
`megadesk_contracts`, shared by Canvas and Supervisor. `importlib.metadata` and the
`MegaDesk.nodes` entry-point group stop being runtime. First-party nodes stop needing
`pip install -e` to appear, and the Dockerfile stops listing each one.

**D8 — Two shells, one product.** Windows native gets a real DPG window; Docker gets
Xvfb plus Selkies. Same graph JSON, same nodes, same Redis pair. Capability flags
(`MEGADESK_FILL_DISPLAY`, `MEGADESK_VIEWPORT_DECORATED`, `REDIS_URL`), never
`if sys.platform`.

**D9 — The voice deck is standalone.** It is too valuable to sit inside MegaDesk. It
becomes its own service reached over API and MCP.

**D10 — Identity stays frozen until FleetRunner settles.** Bench is being actively
reworked. Nothing in MegaDesk imports it yet.

## Why not a sub-canvas

Three concrete properties of the current canvas, not a matter of taste.

Zoom is a single global scalar applied through a shared theme — `apply_theme_zoom` mutates
module-level style items by tag, and `DisplayEngine` keeps one `self.zoom` / `self.pan`
pair feeding `scaled_span` for every member. Two editors at two zoom levels are not
expressible without rewriting the zoom system.

Links are scoped to one editor. There is exactly one `dpg.node_editor` (`graph_editor`,
`main.py:195`). An agent inside a nested editor could not cable to anything outside it,
which defeats the point of putting a squad on the board.

It would be a second host type, immediately after D6 removes the first one.

The file-based subgraph is nearly free by comparison. `GraphModel.load_from` already reads
and validates a candidate graph *before* tearing down the current board, and
`Graphs/CURRENT` already exists as a pointer. Descending is that operation plus a
breadcrumb. The graph document needs one addition: boundary ports, so a squad graph can
declare its external pins.

## What Grok Bot gets wrong, and where our answer already lives

| Grok Bot flaw | Our answer |
|---|---|
| Everyone can talk to everyone | Canvas edges as a deterministic ACL (D5) |
| No SDK to create or modify agents | Bench recipes as node parameters |
| Cannot choose a model | Already a `CLOUDORDER` field |
| Plugins are account-wide | Per-harness auth presets and toolsets |
| Cannot clear a context window | The harness owns the message bank |
| Artifacts pile up on a shared box | Supervisor-owned per-agent workspace and `Logs/` |
| No cost visibility | `fleet_tokens.py` promoted to an Auditor panel |
| Agents cannot drive your machine | Machine harness; Supervisor already `Popen`s locally |

Every flaw is an absence of deterministic control, and an explicit visual graph is
exactly that. This is the product argument, and it is stronger than "Grok Bot but ours."

## The three layers

**Identity** — an agent is a file, not a chat history. Fixed field order, centralized
presets, drift measured in tokens. Fleets get wiped and respawned rather than patched.
*Exists in FleetRunner. Frozen per D10.*

**Runtime** — every agent runs in a common harness: Redis inbox, message bank, trace and
token log, pause and stop. Three isolation variants — LLM-only, sandboxed browser, and
unsandboxed machine. *Does not exist. This is the real build.*

**Control** — the canvas. Agents are compact nodes with pins, edges are the comms
topology, panels cover Catalog, Supervisor, Auditor, and Inspector. *Mostly exists;
needs D6 and D7.*

## Open questions

Named honestly so the prototype does not pretend to answer them.

1. **Harness shape.** How an agent process holds a model endpoint, a message bank, and a
   context window it can be told to clear. Extends `NodeRuntime`, but the design is unwritten.
2. **Boundary ports.** The graph-document addition that lets a squad graph declare
   external pins. Small, but it changes a validated file format.
3. **Sandbox distribution.** D8 resolves the canvas cleanly, but the browser harness needs
   Linux containers, so machine agents and sandbox agents will not have the same story on
   both shells.
4. **Token metering source.** Whether counts come from the harness, the provider response,
   or both, and whether the Auditor reads live Redis or rolled-up logs.
5. **Where FleetRunner code lands.** Proposed as a `Fleet/` area inside MegaDesk's worktree,
   since MegaDesk has the contracts package, the integration harness, and the container —
   but blocked on D10.

## The prototype

**Question it answers:** does a board of ten to fifteen agent nodes read well, stay
legible through wheel-zoom, and keep the Grok Bot charm at node-body scale?

**Build:** one FE-only node package, `Nodes/Agent/agent_node.py`, registered the way nodes
are registered today. Compact body around 200×120: name, a bot face with eyes that track
the cursor, a status lamp, and a token counter. Pins for the comms edge. A fake squad node
that renders as a cluster of faces. All data hardcoded.

**Explicitly out of scope:** no harness, no Redis, no backend, no Bench import, no
discovery refactor, no boundary ports, no real descend. Fake the descend with a second
graph file if you want to feel the breadcrumb.

**How you judge it:** drop a dozen on a board, zoom out, and see whether it looks like a
crew or like clutter. That is the whole test.

`Nodes/Pulse` is the closest existing reference for pulsing-light personality on a compact
node, and `Nodes/Git` for a small node that is mostly pins.

## Sequence after the prototype

1. **Discovery and inspector (D6, D7).** Prerequisite for everything — you cannot put
   thirty agents on a board when each is a 780px dashboard, and you cannot ship agents
   when each needs a Dockerfile line.
2. **Identity as a contract.** Once FleetRunner settles, Bench's `agent.json` becomes an
   `AgentSpec` in `megadesk_contracts` and recipes become graph parameters. This also
   fixes the stale-label bug in `FleetRunner/bugs.txt` by construction, since the label
   becomes a required field rather than something inherited from a snapshot.
3. **The harness.** One node package, three `BeSpec` variants.
4. **Edges as ACL.** New pin kind, plus an `AGENTMSG` wire module alongside `CLOUDORDER`.
5. **Squad and descend.** Boundary ports in the graph document, breadcrumb over `load_from`.
6. **Auditor panel.** FleetRunner's token and traffic analysis reading live `Logs/` and
   Redis instead of Dropbox snapshots. A snapshot becomes "save the graph."
7. **The Grok Bot bridge.** Last, because by then you know which endpoints to expose.
