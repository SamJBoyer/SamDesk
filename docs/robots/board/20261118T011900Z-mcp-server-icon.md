# MCP server advertises the desktop mark

The operator asked for an icon on the SamDesk entry in Cursor's MCP list, using the desktop icon.

`samdesk_engine.mcp.icon` reads `source/docker/samdesk.ico` (byte-identical to `tools/scripts/samdesk.ico`) and the handshake now sends it as a 32×32 PNG data URI on `serverInfo.icons`. ICO is not a handshake MIME type; PNG is one clients have to accept. A missing or unexpected file logs a warning and the server still starts with no icon.

`tests/test_mcp_icon.py` checks the two ICO files match, the corner is clear, the frame pixel is the desktop cyan, and the data URI decodes back to those pixels.

The canvas was restarted so the live server at `http://127.0.0.1:8765/mcp` serves the icon. A client read `serverInfo.icons`: one `image/png`, sizes `32x32`. Cursor has to reload MCP servers before the list picks it up. A March 2026 Cursor forum thread said the client can accept icons and still draw a letter instead; if the list still shows "S" after a reload, that limitation is on Cursor's side and the handshake is already correct.
