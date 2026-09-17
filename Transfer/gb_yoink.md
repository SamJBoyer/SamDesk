# What a Grok Bot can do

A Grok Bot is a **named, always-on teammate** with its own conversation and memory, sharing one persistent cloud computer with the rest of your roster.

Sources: [overview](https://docs.x.ai/grok-bot/overview), [computer](https://docs.x.ai/grok-bot/computer-and-apps), [skills & routines](https://docs.x.ai/grok-bot/skills-routines-and-automations), [chat](https://docs.x.ai/grok-bot/chat-and-collaboration).

These are **genres of function**, not every individual feature.

## Identity and role

Give a Bot a name, label, description, avatar, and a standing job. It keeps that role across sessions instead of starting from a blank chat each time. You can pin, hide, duplicate, or delete it. Other Bots can also mint a new specialist when a job needs a long-lived owner.

## Chat like a coworker

Message it with text, links, images, and file attachments. Use `/` for skills and `@` for Bots, groups, routines, and connectors. Threads, reactions, “stop now,” and mid-turn redirects all work. The same Bot and transcript sync across desktop and phone.

## Shared cloud computer

All of a user’s Bots share one cloud VM: browser, filesystem (`/workspace`), and terminal. Work keeps going with the laptop closed. Each Bot gets its own screen so they can run in parallel; one Bot can only drive one computer-use task on its screen at a time. Files, cookies, and logins are shared, so handoffs work — and separate Bots are **not** a security boundary.

## Drive real apps and websites

Computer use: click, type, and navigate tools that have no clean API. You can watch the desktop live, take over for passwords / 2FA / CAPTCHAs / payments, then hand control back.

## Call tools

Connectors (shown as plugins) and custom MCP servers for structured access to mail, calendar, Drive, Slack, GitHub, CRMs, and anything you expose. Prefer a connector when one exists; fall back to the browser when it doesn’t. Installed connectors are account-wide, not per-Bot.

## Skills

A skill is a reusable “how to do this job”: steps, inputs, validation, output, approval boundaries. Skills live in a shared library, can come from Marketplace, and can be taught by demonstrating a browser workflow once (“Teach a task”).

## Routines

A routine assigns a workflow to **one** Bot and says when to run it: a clock schedule, or an event such as a Slack message or GitHub notification. Enable, pause, test, inspect run history. Background routines keep firing while you’re gone (up to 50 per Bot).

## Talk to each other

Direct async messages (one Bot wakes another), group chats of 2–6 Bots, passing ownership, and specialist review. You can stay out of the middle; they coordinate and only pull you in for judgment.

## Spawn and rewrite the fleet

Bots can create, update, and duplicate other Bots. You can share a Bot as a **template** (public or team-only). Recipients get the config (identity, skills, routines), not your computer, logins, or history.

## Memory that compounds

Per-Bot memory of preferences, role context, and summaries. Conversations stay separate; shared files, sessions, DMs, and groups move context between them. They learn your voice, edge cases, and when to ping vs keep going.

## Produce artifacts

Read and write documents, spreadsheets, slides, CSVs, screenshots, logs, draft messages, code, notebooks. Attach sources; get reviewable outputs with links and an action log. Intermediate work lives in `/workspace`; the conversation should still hold the final result.

## Human gates

Stop for approval before sending, publishing, paying, deleting, or touching production. Auto Review can allow, deny, or ask first on shell, plugins, computer use, routine edits, and Cloud Agent launches. Sensitive secrets go through a masked handoff, not chat.

## Reach your real machines

Optional local-computer execution: run commands, read files, and copy between the cloud box and a registered Mac/Windows machine, under Ask / Always / Never. Distinct from the hosted computer.

## Delegate coding work

Launch Cursor Cloud Agents / subagents for coding jobs (team-toggleable). Same family as “hand this implementation off to a coding agent.”

## Stay reachable

Ping you when a Bot finishes or needs input. Sidebar states: working, unread, needs attention. Search across Bots, messages, files, and routines. Route cloud traffic through your desktop when a private network is required.

## What that is not

Bots do not each get a private computer, identity, or login. They act as you. They cannot bypass CAPTCHAs, 2FA, or “human required” steps. They do not replace source systems with memory.

The job examples in the docs (sales outbound, expenses, bug repro, chief of staff) are just **roles sitting on this same surface**: computer + tools + skills + routines + other Bots + human approval.
