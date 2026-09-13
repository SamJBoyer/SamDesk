---
name: setup-node
description: Setup a new MegaDesk node under Nodes/ with AGENTS.md and API.md at the package root. Use when creating a new node, scaffolding a node package, or when the user asks to setup a node.
---

# Setup Node

Setup a new node in the nodes folder. Create the API.md file and the AGENTS.md file in the base. Pass an AGENTS.md file from the skill folder.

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
2. Create `Nodes/<node_name>/` (repo `Nodes/` folder). Skip if that directory already exists.
3. Copy [AGENTS.md](AGENTS.md) from this skill folder to `Nodes/<node_name>/AGENTS.md` **verbatim**. Do not paraphrase, wrap, or add headings.
4. Create `Nodes/<node_name>/API.md`. Leave it empty unless the user supplied API text.

Do not add other files in this step.
