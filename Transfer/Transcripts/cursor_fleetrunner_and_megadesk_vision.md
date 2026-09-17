# FleetRunner and MegaDesk vision
_Exported on 9/17/2026 at 19:15:53 EDT from Cursor (3.19.7)_

---

**User**

Can you look at docs and try and summarize my mess into a cohesive vision using FleetRunner and MegaDesk?

---

**Cursor**

I'll start by reading through the docs and the two project trees to understand what you've got.

Now let me read the remaining docs and check both project structures.

Now let me look at both project trees to see what actually exists versus what's aspirational.

Let me check the actual code structure of both projects and a few remaining docs.

I read everything in `Docs/`, `Suggestions/`, both repos' docs, and the actual file trees. Here's the synthesis.

## The core realization

You don't have two projects that need merging. You have **one product split across the agent lifecycle**, plus a third thing (the harness) that neither repo has built yet.

**MegaDesk is the runtime and control surface.** It already runs a fleet: `WorkDispatcher` finds labeled issues, publishes `CLOUDORDER` over Redis, `CloudFactory` launches a Cursor cloud agent, the PR comes back through merge-check, and `PRManager` or `AutoIntegrate` gates it. That is a working agent pipeline with human approval gates, a process supervisor, durable logs, and typed cables. The agents just happen to be ephemeral, single-purpose, and coding-only.

**FleetRunner is the identity and audit surface.** `Bench/mint_agent.py` treats an agent as a versioned data file with six fixed fields (`JOB`/`HOW`/`ANTI-JOB` custom, `WAKE`/`VOICE`/`COMMUNICATION`/`COMPUTER_ACCESS` from a shared preset library), measures drift as a character delta against the last snapshot, and the snapshot/token/traffic scripts audit a running fleet. It has no runtime at all — it emits JSON you paste into GrokBot.

So FleetRunner knows *who the agents are*; MegaDesk knows *how work flows between them*. The missing middle, described in `Docs/grok_bot.md` but not built anywhere, is the **harness**: a per-agent process with a Redis pub/sub inbox, a message bank, token accounting, and pause/alter/stop.

And the join is simple: **an agent is a node.** A Bench recipe is a node's `parameters`. The harness is its `BeSpec`. The persona editor is its `InspectSpec`. A cable between two agents is their pub/sub permission. A graph file is a fleet snapshot. That's why the merger feels small — because MegaDesk's node protocol is already the right shape for a persistent agent, it has just never hosted one.

## Why this beats GrokBot rather than copying it

Every complaint in `Docs/grok_bot.md` already has an answer sitting in one of the two repos:

| GrokBot flaw | What already exists |
|---|---|
| Everyone can talk to everyone | Canvas edges as a deterministic comms ACL |
| No SDK to create/modify agents | `Bench/mint_agent.py` |
| Can't choose a model | Already a `CLOUDORDER` field |
| Plugins are account-wide | Per-harness auth presets and toolsets |
| Can't clear a context window | The harness owns the message bank |
| Artifacts pile up on the shared box | Supervisor-owned per-agent workspace and `Logs/` |
| No cost visibility | `fleet_tokens.py` plus the planned Auditor panel |
| Agents can't drive your machine | Machine harness — Supervisor already `Popen`s locally |

The pattern is that GrokBot's flaws are all *absence of deterministic control*, and MegaDesk's whole thesis is a visual graph where control is explicit. That's the actual product argument, and it's stronger than "GrokBot but ours."

## The three layers

**Identity** — an agent is a file, not a chat history. Fixed field order, centralized presets, drift measured in tokens. Fleets get wiped and respawned rather than patched.

**Runtime** — every agent runs in a common harness (Redis inbox, memory bank, trace and token log, pause/stop), with three isolation variants: LLM-only, sandboxed browser VM, and unsandboxed machine. This maps directly onto `BeSpec` + `NodeRuntime` heartbeats, which MegaDesk already has.

**Control** — the canvas. Agents are compact nodes with pins; edges are the comms topology; panels give you Catalog, Supervisor, Auditor, and Inspector. Human gates are already nodes.

## The unresolved forks

These are the places your docs actively contradict each other, and they're worth deciding before any code moves.

**Companion or replacement.** `Docs/grok_bot.md` opens by saying this stays a companion app and GrokBot remains the chat front door hitting your endpoints. Then the PRD half of the same file specifies chat panels, routines, groups, and cute avatars with cursor-tracking eyes — which is a replacement. This decides whether you build a chat UI at all, so it's the highest-leverage call.

**The discovery refactor is a prerequisite, not a nice-to-have.** `Suggestions/discover_suggestions.md` argues for filesystem discovery over `importlib.metadata` entry points, one compact node host type, and dense UI moving to an inspector panel. You cannot put thirty agents on a board when each node is a 780px dashboard, and you cannot ship agents when each one needs a `pip install -e` line in the Dockerfile. This has to land first.

**Distribution gets harder with agents.** `Suggestions/distribution.md` cleanly resolves Windows-native versus Docker for the canvas, but the sandboxed browser harness needs Linux containers, so "machine" agents and "sandbox" agents won't have the same story on both shells.

**Two loose threads.** `temp_actions.md` says the voice deck must be cleaved out of MegaDesk into a standalone service talking over API and MCP. And `FleetRunner/bugs.txt` notes that minting inherits stale labels from the snapshot — which the identity-as-contract work fixes by construction, since the label becomes a required recipe field.

## Suggested order

Absorb FleetRunner into MegaDesk's worktree as a `Fleet/` area rather than the reverse, since MegaDesk has the contracts package, the integration harness, and the container. Then: land filesystem discovery and the inspector panel; promote Bench's `agent.json` into `megadesk_contracts` as an `AgentSpec` so recipes become graph parameters; build the common harness as one node package with three `BeSpec` variants; add an `AGENTMSG` wire alongside `CLOUDORDER` so edges become the ACL; rebuild FleetRunner's token and traffic analysis as an Auditor panel reading live `Logs/` and Redis instead of Dropbox snapshots. The GrokBot bridge comes last, because by then you'll know what endpoints to expose.

**Next step**

> **Where should this vision live?**
> - Write it to Docs/journey.md (Recommended — it's empty and open)
> - Expand the root AGENTS.md so every agent session gets it
> - Both: full doc in Docs/journey.md, short pointer in AGENTS.md
> - Leave it in chat for now

> **The companion-vs-replacement fork decides whether you build a chat UI. Which is it?**
> - Companion — GrokBot stays the chat front door, we expose endpoints
> - Replacement — we build chat panels, routines, and avatars on the canvas
> - Undecided — write it up as an open question with both paths costed

---

**User**

I think that this accurately reflects where the project really is. I think that the companion is a better idea, but I do want to lift a lot of the UI decisions entirely because I think that they're really good. In that case, it isn't a replacement; it's just a shared aesthetic between the two products. FleetRunner is actively being improved on a different monitor, so don't read into it too concretely, but the general premise is still the same. I am coming around to the idea that an agent, in this sense, is just a node. The bigger question is whether or not an agent or a group of agents belongs in its own huge little sub-canvas window that can be moved around and follows slightly special rules. 

---

**Cursor**

The synthesis is above — no file changes made. The short version: FleetRunner defines *who* your agents are, MegaDesk defines *how work flows between them*, and the missing piece is a per-agent harness that turns a minted persona into a Supervisor-managed process. Once you accept that an agent is just a node, the merger is mostly reusing MegaDesk's existing node protocol rather than writing new architecture.

Whenever you want, I can write this into `Docs/journey.md`, or dig into any one of the forks — the companion-vs-replacement question is the one that changes the most downstream work.

Good — companion with a shared aesthetic is a much cleaner line. Let me check how the canvas actually handles zoom, hosting, and the editor itself before I answer the sub-canvas question, since that's where it lives or dies.

Let me confirm two things I want to lean on: how zoom is applied, and the pin-kind vocabulary.

Confirmed both things I needed. Here's my read.

## Short answer: no live sub-canvas, but yes to the thing you actually want

Make the group a **Squad node** — one compact node on the main board whose pins are the group's boundary ports, and double-clicking it *descends* into that squad's graph with a breadcrumb back. You get everything the sub-canvas instinct is reaching for (a thing you can drag around, that contains agents, that has its own internal wiring) without a second host type.

## Why a real nested editor fails specifically in your codebase

This isn't a taste objection. Three concrete things in the canvas today:

**Zoom is one global scalar applied through a shared theme.** `apply_theme_zoom` walks a module-level `_STYLE_ZOOM` list and mutates theme style items by tag, and `DisplayEngine.zoom_by` keeps a single `self.zoom` and `self.pan` that feed `scaled_span` for every member. Two editors at two different zoom levels aren't expressible — the theme is process-wide. You'd be rewriting the zoom system, which is the one part you've explicitly invested in.

**Links are scoped to a single editor.** There's exactly one `dpg.node_editor` (`graph_editor`, `main.py:195`). An agent sitting inside a nested editor could not cable to anything outside it, which defeats the purpose — the entire reason a squad is on the board is that it wires to other things.

**It's a second host type, which you already decided to kill.** `Suggestions/discover_suggestions.md` argues for one compact native node host with dense UI in the inspector, precisely because scrolling mini-app shells don't survive wheel-zoom. A sub-canvas window would be the worst version of that pattern, reintroduced right when you're removing it.

## Why the file-based subgraph is nearly free

`GraphModel.load_from` already reads and validates a candidate graph *before* tearing down the current board, and `Graphs/CURRENT` already exists as a pointer. Descending into a squad is that operation plus a breadcrumb. The graph document (`members` + `connections`) needs one addition: boundary ports, so a squad graph can declare "these are my external pins." A squad is then just a graph file that happens to advertise pins — same format, same loader, same tests.

This is the standard subgraph pattern (Blender node groups, Houdini, Unreal) and it's standard because it's the one that doesn't fight the renderer.

## The "slightly special rules" that are actually real

Worth separating the genuine differences from the imagined ones, because only one of them touches the engine.

The real one is **edge semantics**. Your cables today deliver a value — a `git` pin pushes a URL to every cabled sink. An agent edge means something different: *A is permitted to publish to B*. Same wire, different meaning, and it's the whole basis of your answer to GrokBot's "everyone can talk to everyone." Notably `PIN_KINDS` is already `("signal", "color", "gate", "work", "git", "wildcard")` — and `wildcard` is documented as "a trigger, not a new accent," which lines up exactly with the wildcard input/output connections you described for agents in `Docs/grok_bot.md`. That contract may already be half-built.

The ones that feel special but aren't: long-lived stateful processes with pause and stop are just `NodeRuntime` heartbeats plus shutdown keys, which `CloudFactory`'s backend already does. Token accumulation is inspector and auditor panel content. Neither needs a host rule.

So: agents need a pin kind and an inspector, not a new kind of window.

## One argument from the aesthetic

Since lifting the UI is the point of keeping GrokBot's look — the cute bot with tracking eyes only works as a **node body**. At roughly 200×120 it's a character on your board. Put that same bot inside a scrolling sub-canvas window and it degrades into a row in a list, which is what GrokBot's sidebar already is and the thing you're trying to improve on. `Pulse` already proves the compact node can carry pulsing-light personality at that size.

The squad-as-node framing actually helps here too: a collapsed squad can render as a little cluster of bot faces peeking out, which reads better than a window titled "Squad 3."

---

**User**

That feels reasonable. Do you think that this is enough clarification to go with a little test prototype to see how this looks? If not, then tell me. If so, then combine all of the docs into one useful and actionable document.

---

**Cursor**

Yes — enough for a prototype, with one scoping caveat.

The aesthetic question is **completely independent** of every architectural question still open. Whether a board of a dozen agent nodes reads well at zoom doesn't depend on how the harness runs, how identity is stored, or how discovery works. So you can build an FE-only agent node today against the existing entry-point discovery, with hardcoded fake data, and learn the real thing you want to learn.

The caveat: keep it FE-only and don't import FleetRunner. You said Bench is actively moving on another monitor, and the one way this prototype turns into wasted work is if it starts depending on an `AgentSpec` contract that's still being rewritten.

Let me write the combined doc into the empty `Docs/journey.md`.

Written to [`Docs/journey.md`](C:\Users\WORKER\Desktop\Ultimate\Docs\journey.md).

**On the prototype: go.** The one thing that would have blocked you — "is a squad a window or a node" — is now answered on technical grounds, and everything still open (harness design, boundary ports, identity contract) sits underneath the visual layer rather than in front of it. An FE-only agent node with fake data can't be invalidated by any of those decisions later.

The doc folds in all eight source files plus the two calls from this conversation. Its spine is ten numbered decisions (D1–D10), so when a future session asks "why isn't the squad a window," D4 points at the global theme zoom and the single `node_editor` rather than re-litigating it. I left the source docs in place and noted they're now source material.

Two things worth knowing about how I wrote it:

I gave **open questions their own section** rather than burying them, because the honest state is that the harness — the actual new build — is still undesigned, and a plan that reads as fully-solved would be lying to whoever picks this up next. Same reason D10 explicitly freezes identity: you told me FleetRunner is moving, and the fastest way to waste the prototype is to have it depend on a contract that's mid-rewrite.

The **prototype section is scoped by exclusion** — it lists what not to build more specifically than what to build, since the risk isn't that it's too small, it's that it quietly becomes the architecture. Its success test is one sentence: drop a dozen on a board, zoom out, and see whether it looks like a crew or like clutter.

