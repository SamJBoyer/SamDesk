---
name: setup-node
description: Setup a new SamDesk node under nodes/ with AGENTS.md and API.md at the package root. Use when creating a new node, scaffolding a node package, or when the user asks to setup a node.
---

# Setup Node

Setup a new node in the nodes folder. Create the API.md file and the AGENTS.md file in the base.

Node implementation policy: [`docs/policies/node-style.md`](../../../docs/policies/node-style.md).

## File Structure

```
node_name/
AGENTS.md
API.md

Add these inside the API.md 

<API>


</API>
<connections>


</connections>

```

## Instructions

1. Take `node_name` from the user. If they did not give one, ask before writing files.
2. Create `nodes/<node_name>/` (repo `nodes/` folder). Skip if that directory already exists.
3. Create `nodes/<node_name>/AGENTS.md` with exactly: `Follow docs/policies/node-style.md.` (pointer only — do not copy the full policy).
4. Create `nodes/<node_name>/API.md`. Leave it empty unless the user supplied API text.

Do not add other files in this step.
