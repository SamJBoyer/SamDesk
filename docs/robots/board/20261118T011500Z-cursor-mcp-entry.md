# SamDesk added to the user Cursor MCP list

The operator asked to register the Engine MCP server with their Cursor MCP servers.

Added `samdesk` to `%USERPROFILE%\.cursor\mcp.json` (the user-level list, next to the existing remote entries):

```json
"samdesk": { "url": "http://127.0.0.1:8765/mcp" }
```

That is the loopback Streamable HTTP endpoint the canvas publishes. The repo-root `.mcp.json` is the Claude Code registration and was left as it is. No project `.cursor/mcp.json` was created. Cursor has to reload MCP servers before the new entry shows up.
