# MCP server review fixes (issue #412)

Reviewed commits a698886..6f65718. Threading, Host and Origin checks, path
handling, read-only mode, secrets, and `arrange` were fine (details in the review
reply). Five data-safety and honesty gaps in `source/engine/samdesk_engine/mcp/workspace.py`
were fixed, with tests in `tests/test_mcp_review.py`:

- `save_graph(name, overwrite=true)` replaced another graph's file with no backup.
  It now copies that file to `graphs/.mcp-backup/` first.
- A backup was marked done before the copy ran, so one failed copy (disk full) let
  every later change go ahead with no backup. It is now marked after the copy, and
  the lock is held while copying so a parallel call cannot change the graph first.
- Two backups of the same file in one second replaced each other
  (`<stamp>-<name>`). A counter is added when the name is taken.
- `save_graph` with no name said "saved" when the model had blocked saves (the
  boot graph was refused). It now errors and points at `save_graph(name=...)`.
- Graph names with a dot (`v1.2`) resolved through `Path.stem` to `v1.json`, so
  `open_graph` opened a different file than `list_graphs` showed. Paths are now
  `<graphs home>/<name>.json` exactly.

Left as bug notes: `docs/bugs/mcp_server_review_leftovers.md`.

Full suite before the fixes: 13 failed (the known 4 ImNodes-selection and 9 zoom-2.0
`test_node_layout` cases), 1351 passed, 2 skipped.
