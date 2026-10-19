## Grok Bot Overview: 

I think that GrokBot has a great idea for a very flexible, human-centric orchestration layer. It has a very nice aesthetic. It is fairly easy to use, and it is synchronized between multiple devices. However, as a serious AI product, it has some pretty clear flaws.

Problems that I've noticed:
- There is no explicit control over the cloud computer. Artifacts can build up, and you don't have an easy way to erase them. If there are documents that tell agents what to do and you don't wipe them all out, agents are going to continuously read them and get misdirected forever.
- All agents can talk to other agents, which means that you have to burn a lot of tokens keeping order and enforcing chain of command.
- There is no SDK that allows you to programmatically create, change, delete, and modify agents.
- All plugins go to all robots, which means that you can't really create specialists with special TOOL sets. 
- Agents can't drive your computer as easily as they can drive thier own. 
- There is no way to deterministically stop some agents from talking to other agents.
- You cannot choose the model of an agent.
- You cannot manually clear the context window of an agent.

What we are trying to do is take some of the good things about it and then turn it into a separate product that is a companion app to GrokBot instead of a replacement. GrokBot will remain in its current form, but a lot of the more advanced delegation is going to be offloaded. GrokBot will remain as a good desktop iOS app Whose main job is hitting endpoints for sophisticated orchestration instead of stumbling through it itself. 

## How to replicate and improve 

At a high level, a Grok bot is basically just a self-directed agentic graph where every single node is an agent in a harness that can theoretically talk to any other node. All agents share a computer and are fairly empowered via this cloud computer, endpoints, and MCP tools.


- Agents can be dragged onto the canvas.
- Edges between agents define who they're allowed to talk to.

COMMS: 

- Agents are sleeping until triggered.
- Agents have wildcard input and output connections.
- Connections formed will add pub/sub to the agents.

## HARNESSES: The harness is where we're going to get most of our variety. 

Common: All agents will run inside of a harness that has a single node that performs Redis pub/sub, and caches messages in a memory bank Until the LLM can get to the message. This harness will be in charge of pausing, altering, and stopping LLM runs. LLMs need to produce traces and count tokens for each agent. 

Tools: will have access to tools via auth presets, which can be applied and distributed Two separate agent harnesses. These govern auth-related things like MCP tools and network.

Unique: 
- Browser: These agents will have their own virtual machine that will run inside of a sandbox, and they will have their own Chromium, Playwright, Or puppeteer browsers. They will have persistent memory using a volume.
- Machine bots: These agents will run on the local computer unsandboxed: 
- Network only: These agents will have no access to anything other than the ability to hit endpoints.

## PRD


<CRUD>

Agent panel that lets you set the persona, routines, tools, name, title, type, and toolsets (maybe connections?)
- Connectors (shown as plugins) and custom MCP servers for structured access to mail, calendar, Drive, Slack, GitHub, CRMs, and anything you expose. Prefer a connector when one exists; fall back to the browser when it doesn’t.

Saves each agent as a JSON With a unique ID
- Spawn and rewrite the fleet programtically agents can be stored as a file.

</CRUD>
<ON-GRAPH>


Double-clicking on an agent opens it up in the agent panel.

Single click opens up a chat window in a chat panel

Can draw connections between agents for comms, And agents can hit wildcard endpoints. Agent connections send pub/sub messages via Redis.

- Message it with text, links, images, and file attachments. Use / for skills and @ for Bots, groups, routines, and connectors. Threads, reactions, “stop now,” and mid-turn redirects all work.

- A routine assigns a workflow to one Bot and says when to run it: a clock schedule, or an event such as a Slack message or GitHub notification. Enable, pause, test, inspect run history. Background routines keep firing while you’re gone (up to 50 per Bot).

</ON-GRAPH>
<asthetics>

Cute visualization: there needs to be a cute grok-bot-like agent. Must have customizeable shapes and colors. Agents need to be able to look around with their eyes to follow the cursor or randomly. 

</asthetics>
<audit>

All agents must keep a durable log of their trace, communication history, tool calls, and results.
Integrate the FleetRunner auditing panel.

</audit> 
<harnesses>

- Talk to each other via redis pubsub 

Memory and volume control? 

<llm-only>
LLM has no other abilities besides hitting an LLM endpoint, running MCP tools, and using the harness.
</llm-only>
<sandbox>
Run inside of a sandbox and control a browser to drive real apps and websites
</sandbox>
<machine>
Agent runs inside the host machine.
</machine>


</harnesses>

<unsorted>

You can watch the desktop live, take over for passwords / 2FA / CAPTCHAs / payments, then hand control back.

- Read and write documents, spreadsheets, slides, CSVs, screenshots, logs, draft messages, code, notebooks. Attach sources; get reviewable outputs with links and an action log. Intermediate work lives in /workspace; the conversation should still hold the final result.

- Stop for approval before sending, publishing, paying, deleting, or touching production. Auto Review can allow, deny, or ask first on shell, plugins, computer use, routine edits, and Cloud Agent launches. Sensitive secrets go through a masked handoff, not chat.

- Optional local-computer execution: run commands, read files, and copy between the cloud box and a registered Mac/Windows machine, under Ask / Always / Never. Distinct from the hosted computer.

- Launch Cursor Cloud Agents / subagents for coding jobs (team-toggleable). Same family as “hand this implementation off to a coding agent.”

- Ping you when a Bot finishes or needs input. Sidebar states: working, unread, needs attention. Search across Bots, messages, files, and routines. Route cloud traffic through your desktop when a private network is required.

</unsorted>

