# Cursor Skill

Picks a Cursor skill on the cabled repository, at the target branch, and broadcasts it as a COMMAND.

REPO and TARGET are inputs on the left. COMMAND is the output on the right. The dropdown lists directories under `.cursor/skills` that contain `SKILL.md`, including nested directories (`pack/visual-qa`). The list is read with the GitHub contents API at `ref` equal to the TARGET branch. With no TARGET cable the request omits `ref`, so GitHub uses the repository's default branch. Changing either cable re-lists.

Choosing a skill broadcasts the text of its `SKILL.md`. One line comes first, naming the skill and the path, then the file. The choice is the `SKILL` parameter.

The lamp uses the same colors as GH Access Node: grey idle, blue listing, green connected, orange rate limited, red error. Hovering it names that state. An unreachable repo is an error. A repo that exists with no `.cursor/skills` directory is connected and empty.

Reads go through `samdesk_contracts.human_gate` (`github_request`), including ETag and rate-limit handling. This node does not read the local checkout.
