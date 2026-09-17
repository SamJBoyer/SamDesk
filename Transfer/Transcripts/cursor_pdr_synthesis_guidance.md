# PDR synthesis guidance
_Exported on 9/17/2026 at 19:19:04 EDT from Cursor (3.19.7)_

---

**User**

@PRDs/grok_bot.md How do I best synthesize this PDR into one clear and coherent document?

---

**Cursor**

I'll read the Grok Bot PRD and related product notes so the synthesis advice matches what's actually in the document.

The current file is four drafts stacked in one place. Synthesize it by **re-sorting every bullet onto one object model**, then writing a new PRD from that model. Do not polish the existing order.

## Why it does not cohere yet

`PRDs/grok_bot.md` currently mixes:

1. A **critique** of GrokBot (shared computer, all-to-all talk, no SDK, no per-agent tools).
2. An **architecture thesis** (canvas graph, Redis pub/sub, three harness types).
3. A **feature dump** tagged `<CRUD>`, `<ON-GRAPH>`, `<audit>`, etc.
4. A near-verbatim paste of `gb_yoink.md` in `<unsorted>` (chat `/` `@`, live desktop takeover, Auto Review, Cursor Cloud Agents, local-computer copy).

Those are different jobs. The GrokBot paste is especially dangerous: it reads like *your* product unless you mark it as “source behavior, not committed scope.”

The spine that actually holds the product together is already in the middle of the file:

> A Grok Bot is a self-directed agentic graph. Nodes are agents in harnesses. Edges are who may talk.

Write the PRD around that sentence. Everything else is either a property of an agent, a property of an edge, a harness capability, or out of scope.

## How to synthesize (do this in order)

**1. Split source lines into four piles before writing.**

| Pile | What goes here | From this file |
|---|---|---|
| **Problem / anti-goal** | Why GrokBot is the companion, not the product | Artifact buildup, all-to-all comms, no SDK, plugins-to-all, no model pick, no context clear |
| **In product** | You will ship it | Agent JSON + ID, drag onto canvas, comms edges, Redis pub/sub, sleep-until-wake, harness pause/stop, traces + tokens, auth presets, three harness types, agent panel, chat panel, audit log, cute avatars |
| **Maybe later** | Useful, not v1 unless you decide | Routines (50/bot), Cursor Cloud Agents, live desktop takeover, Auto Review, `/` skills, `@` groups |
| **Not ours** | GrokBot stays GrokBot | Multi-device sync of *their* app, marketplace skills, “act as you,” shared cloud VM as the security model |

If a line cannot land in one pile in 10 seconds, it is an open decision, not a requirement. Put it in a **Decisions** section at the top, not in the body.

**2. Freeze the product sentence.**

Something like:

> This is a **companion orchestration desk** for GrokBot. GrokBot stays the human chat/sync client. This product owns fleet CRUD, allowed comms, harness isolation, and audit. It is a MegaDesk graph whose members are agents.

That one sentence kills a lot of unsorted GrokBot chrome (phone sync, marketplace, “they act as you”).

**3. Hang every requirement on five objects.**

Do not organize by XML tag or by “how GrokBot docs are written.” Organize by:

1. **Agent** — JSON on disk: id, name, title, persona, type/harness, model, toolset, costume.
2. **Harness** — common (Redis inbox, pause/stop, traces, tokens) + one of: LLM-only, sandbox+browser, host machine.
3. **Edge** — allowed talk. No edge ⇒ no talk. Wildcard I/O is a pin type, not “everyone can ping everyone.”
4. **Auth preset** — MCP/connectors/network, applied per harness, not account-wide.
5. **Audit record** — durable trace, messages, tool calls, results (FleetRunner panel).

If a bullet does not change one of those five, it is UX chrome or it is out of scope.

**4. Write requirements as decisions, not notes.**

Replace “maybe connections?”, “Memory and volume control?”, and pasted GrokBot paragraphs with one of:

- **Must:** Agents persist as JSON; spawn/rewrite is file + API.
- **Must not:** Plugins are global; comms are fully connected by default.
- **v1 / later:** Routines, human-gate Auto Review, live desktop takeover.
- **Open:** Persistent volumes for browser harnesses.

**5. Keep MegaDesk out of this PRD except as the shell.**

`PRDs/megadesk.md` already owns canvas, panels, FeSpec/BeSpec, Windows vs Docker. This PRD should say “agents are graph members; Catalog / Supervisor / Auditor / inspector are MegaDesk chrome” and stop. If you merge both files you will get another unsorted dump.

## Outline to write into

Use this as the new document, top to bottom:

1. **One-liner and relationship to GrokBot**  
   Companion, not replacement. GrokBot hits endpoints; this desk designs the fleet.

2. **Problems we are fixing**  
   Short list from the overview. Each problem maps to a later requirement (wipe artifacts → volume/workspace control; all-to-all talk → edges; no SDK → agent JSON/API; plugins-to-all → auth presets; no model / no context clear → agent panel).

3. **User and jobs**  
   Who uses the desk (you / a fleet operator). Jobs: mint a specialist, constrain who it may talk to, give it a harness and tools, watch traces, wipe or respawn.

4. **Object model**  
   Agent, harness, edge, auth preset, audit. JSON schema sketch. Unique IDs. File as source of truth (this is also the SDK).

5. **Graph UX**  
   Drag agent onto canvas. Double-click → agent panel. Single-click → chat panel. Draw edges = Redis pub/sub. Sleep until trigger. Cute costume + eye-follow as a visual requirement, not a separate essay.

6. **Harness matrix (the real product)**  

   | Type | Where it runs | Tools | Persistence |
   |---|---|---|---|
   | LLM-only | harness only | LLM + MCP + inbox | message cache |
   | Sandbox / browser | own VM + Chromium/Playwright | computer-use | optional volume (decide) |
   | Machine | unsandboxed host | local files/commands | host FS |

   Common row: Redis pub/sub, pause/alter/stop, traces, token counts.

7. **Comms rules**  
   Allowed talk = edges. Deterministic isolation. Wildcard endpoints as explicit pins. This is the answer to “burn tokens keeping chain of command.”

8. **CRUD / SDK**  
   Agent panel fields. Programmatic create/update/delete from the same JSON. Do not invent a second agent store.

9. **Audit**  
   What is logged, where it lives, FleetRunner panel as the viewer.

10. **Out of scope / later**  
    Explicit. Move the `<unsorted>` GrokBot list here unless you promote a line into sections 5–9.

11. **Open decisions**  
    Volumes, whether connections live on the agent JSON or only on the graph, v1 harness set, whether routines exist in this product or stay in GrokBot.

## Concrete cuts and merges

- **Delete or quarantine `<unsorted>`.** It is `gb_yoink.md`. Keep a one-line pointer: “GrokBot capability catalog lives in `gb_yoink.md`; do not treat it as this PRD.”
- **Merge connectors.** They appear in CRUD and again in unsorted. One rule: connectors/MCP attach via **auth presets per harness**; prefer connector over browser.
- **Merge chat.** Chat panel on single-click is yours. `/` skills, `@` groups, reactions, mid-turn redirect are GrokBot-client behavior until you claim them.
- **Merge “shared computer” vs harnesses.** GrokBot’s shared VM is a **problem you are rejecting**. Your model is isolated harnesses (LLM / sandbox / machine). Do not also require a shared `/workspace` unless you explicitly want one shared volume *plus* isolation.
- **Routines vs WAKE.** FleetRunner already has WAKE as a shared field. Either routines are GrokBot-side (clock/Slack/GitHub → hit your wildcard endpoint) or they are first-class on the agent. Pick one in Open decisions.
- **Human gates / Auto Review / live takeover** are MegaDesk HumanGates + sandbox UX, not GrokBot clones. If they ship, specify them as inspector/panel behavior on the sandbox harness, not as a paste from xAI docs.

## What to decide before the prose will stay coherent

These four forks are why the current draft argues with itself:

1. **Is the shared computer gone, or only optional?** Harness types say gone; unsorted `/workspace` says kept.
2. **Are comms graph-only, or also stored on the agent JSON?** CRUD says “maybe connections.”
3. **Which harnesses are v1?** Three types plus “network only” in the prose vs three tags later.
4. **Does this product own routines, skills, and human approval, or only fleet + comms + audit?**

Until those are picked, any “clear” rewrite will still read like two products.

A useful test after the rewrite: a stranger should be able to answer “what is an agent, who can it talk to, where does it run, and how do I wipe it?” from one page. If they still need `gb_yoink.md` to understand *your* product, the synthesis failed.

I can draft that single PRD from the outline above, with unsorted items parked as later/out-of-scope, if you want that next.

