---
name: debug_with_logs
description: Debug SamDesk using worktree session transcripts under output/logs/. Use when diagnosing node/canvas/supervisor failures, designing fixes from runtime evidence, or when the user mentions logs, CURRENT, agent transcripts, or debugging SamDesk behavior.
---

# Debug with Logs

Always look at the current log for the most up-to-date information and use this information in your design/debugging.

## Locate the live session

1. Read `output/logs/CURRENT` (JSON pointer: `session`, `started_at`, `supervisor_pid`).
2. Open `output/logs/{session}/` from that pointer — **not** an older timestamp folder.
3. Prefer these files over Redis guesses, chat memory, or stale session folders.

Older timestamp folders are previous Supervisor generations. Canvas reopen does not rotate logs while the same Supervisor stays alive.

## What lives where

| Source | File |
|--------|------|
| Supervisor | `supervisor.md` |
| Canvas / FE host | `canvas.md` |
| Node BE stdout/stderr | `{endpoint}.md` (e.g. `CursorCloudFactory.md`) |
| Agent traces | `output/Traces/<graph>/issue-<n>/<agent_id>.jsonl` |
| FPS | `output/perf/fps.log` (not a line in `canvas.md`) |

Authority: `docs/robots/ROBOTS.md` (opening log paths, Redis). Do not treat Redis stream bodies as log substitutes.

## Workflow

1. Read `output/logs/CURRENT` → resolve the live folder.
2. Skim the relevant `{endpoint}.md` / `canvas.md` / `supervisor.md` for the failing path.
3. Ground the diagnosis and any design or code change in what those files actually show (errors, launch/exit banners, stack traces, agent steps).
4. After a fix and a re-run, re-read `output/logs/CURRENT` (session may have rotated) and the new session files before declaring success.

## Do not

- Skip logs and debug from assumptions alone.
- Use a non-current timestamp folder when `output/logs/CURRENT` points elsewhere.
- Put log line bodies on Redis streams.
- Look for `fps N` inside the session log; that report is `output/perf/fps.log`.
