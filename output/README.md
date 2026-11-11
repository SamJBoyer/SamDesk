# Output

Runtime output for this worktree. Session logs, agent traces, ingress, and performance reports are children of this folder.

- `logs/CURRENT` — JSON pointer at the live session folder (`session`, `started_at`, `supervisor_pid`).
- `logs/{timestamp}Z/` — one folder per Supervisor generation. Log files are born here and never moved. Canvas, supervisor, and node transcripts stay in this folder so they do not sit in the root of `output/`.
- `logs/{timestamp}Z/{node}.md` — one file per node in that session (append). `supervisor.md` and `canvas.md` are the infrastructure logs.
- `Traces/<graph>/issue-<n>/<agent_id>.jsonl` — one JSONL trace per cloud agent run (prompt, thinking, assistant blocks, tool calls and results). Outside the session folders, so a restart appends to the same file.
- `Traces/<graph>/issue-<n>/<agent_id>.log` — that agent's session lines (`<ts> [<level>] <node>: <line>`).
- CloudFactory and CloudRemote publish both to Redis db 1 (`AGENTTRACE`, `AGENTLOG`); the Engine's trace-sync thread writes these files. With the canvas closed they wait in Redis. Layout: `SamDesk-Contracts/redis/README.md` (Agent traces).
- `perf/fps.log` — frame rate and dropped-frame lines, one file for every session. Past a megabyte the oldest half is dropped. These are not written into the session logs.
- `ingress/pull-requests.jsonl` — signed `pull_request` packets, one JSON object per line.
- `ingress/events.jsonl` — one line per signed delivery (`event`, `action`, `number`, `merged`, `base`). The raw body is not kept.
- `ingress/state.json` — the ngrok tunnel address (`public_url`) and `error` when the tunnel is down.

A session starts when a Supervisor BE starts, not when SamDesk-Canvas opens. Reopening the canvas while Supervisor is still alive appends to the same session. Read `logs/CURRENT`, then that folder.

`SAMDESK_LOGS_ROOT` overrides this folder. `SAMDESK_LOGS_DIR` is one live session folder under `logs/`.

Display-stack logs (`/tmp/selkies.log`, `/tmp/xvfb.log`, `/tmp/pulseaudio.log`) stay outside this tree.
