# MCP server: review leftovers (low severity)

Found 2026-11-17 reviewing commits a698886..6f65718 (issue #412). The data-safety
gaps from that review were fixed (see the board card
`20261117T212000Z-mcp-review-fixes.md`); these were left alone.

1. **Host check accepts odd ports.** The SDK's `TransportSecuritySettings` treats
   `127.0.0.1:*` as a wildcard, so `Host: 127.0.0.1:65027@evil.com` and
   `Host: 127.0.0.1:abc` get a 200. A browser cannot send either (its `Host` is
   the URL's hostname and port), so DNS rebinding is still blocked: a missing
   Host is 400, and `evil.com`, `localhost.evil.com`, `127.0.0.1.evil.com`,
   `0.0.0.0`, `127.1`, `::1` without brackets, and the long IPv6 form are all 421.
   Origin `null`, `file://`, and any non-loopback origin are 403. Fix, if wanted:
   a small ASGI wrapper that requires `^(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$`.
2. **`SAMDESK_MCP_READONLY` fails open on an unknown value.** Only `1`, `true`,
   `yes`, `on` turn it on; `2` or `enabled` leave the server writable. A
   mutating-by-default switch is safer read the other way (anything not
   `0`/`false`/`no`/`off` and not empty means read-only).
3. **Nicknames and `call_action` results have no size cap.** A nickname goes into
   the graph file, `describe_graph`, and the status strip as given (whitespace is
   collapsed). Add `maxLength` to the `nickname` schema. `call_action` returns
   whatever the node function returns (all current ones are small lists).
4. **`screenshot` with target `graph` or `member` calls `fit_view()`**, which
   moves the operator's pan and zoom even in read-only mode. It changes the view,
   not the graph, but the operator sees it jump.
5. **Actions run on the frame thread with a 60 s budget.** Every current action
   is quick or hands off to a worker, so none stalls the UI. A future blocking
   action would freeze the canvas for that long; `NodeAction` has no
   "blocking" flag to route it off-frame.
6. **`sse_starlette` logs "Task was destroyed but it is pending"** (its
   `_shutdown_watcher`) when the server stops while a client's SSE stream is open.
   Noise only; the port frees and the thread joins.
7. **`arrange` and `describe_graph` recurse** per cable chain (`_acyclic`,
   `layers`). A chain of about 900 nodes would hit Python's recursion limit.
   Not reachable on a real board.
