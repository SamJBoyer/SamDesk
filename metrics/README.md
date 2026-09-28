# Metrics

Runtime output for this worktree. Session logs, agent traces, and performance reports are children of this folder.

- `CURRENT` — JSON pointer at the live session folder (`session`, `started_at`, `supervisor_pid`).
- `{timestamp}Z/` — one folder per Supervisor generation. Log files are born here and never moved.
- `{node}.md` — one file per node in that session (append). `supervisor.md` and `canvas.md` are the infrastructure logs.
- `Traces/<graph>/issue-<n>/<agent_id>.jsonl` — one JSONL trace per cloud agent run (prompt, thinking, assistant blocks, tool calls and results). Outside the session folders, so a restart appends to the same file.
- `perf/fps.log` — frame rate and dropped-frame lines. These are not written into the session logs.

A session starts when a Supervisor BE starts, not when MegaDesk-Canvas opens. Reopening the canvas while Supervisor is still alive appends to the same session. Read `CURRENT`, then that folder.

Display-stack logs (`/tmp/selkies.log`, `/tmp/xvfb.log`, `/tmp/pulseaudio.log`) stay outside this tree. See `Docs/node_protocol.md` (Logging standard).
