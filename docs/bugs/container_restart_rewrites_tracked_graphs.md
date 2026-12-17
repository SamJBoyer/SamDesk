# A canvas restart rewrites the open tracked graph with filled-in defaults

Found 2026-11-17 during the MCP Docker check.

The working tree was clean. Then `python tools/scripts/up.py` recreated `samdesk-canvas` and `docker restart samdesk-canvas` ran. After that, `graphs/ark.json` (tracked, open at the time) showed a diff: every member's `"parameters": {}` was replaced by its declared defaults (`MAX_DEPTH: "2"`, `TIMER_SEC: "1.0"`, `GIT_URL: ""`, ...). No one had edited the graph. The MCP backup taken before the first agent change already held the rewritten file, so the rewrite came from the restart: either save-on-shutdown or the load-and-save path filling in parameters. It was not an MCP tool.

The content means the same thing, but every restart leaves tracked graphs dirty in git, and agents and humans have to decide whether to commit or revert noise.

Fix options: do not save on shutdown when nothing changed (compare against the loaded payload), or keep `parameters` sparse on save (write only values that differ from the default).
