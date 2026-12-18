# ClaudeCodeFactory back-end: last polish (canvas side)

## Issue

#555, PR #568. The verification review's remaining item for this side; the runner side is `20261218T150000Z-569-agent-host-polish.md` (PR #570, merged into this branch).

## Change

**`\u`-escaped tokens.** The canvas redacted raw bytes before `json.loads`, so a line the agent wrote with JSON `\uXXXX` escapes of a token decoded to the real token in AGENTTRACE and AGENTLOG. `control.redact_value` now redacts every decoded string and key, recursively, in `AgentControl.read_events` (before anything is traced) and in `stream.parse_line`. Test: an event with the canvas's `GH_TOKEN` written as escapes; the trace streams and the run hash hold only `[redacted]`.

## Verified

`test_claude_code_factory.py` 51 passed (non-root); with `test_agent_host.py` and `test_agent_host_e2e.py` as root with the slot users, 95 passed, 1 skipped (`NET_ADMIN`). 379 passed across the related suites against a private Redis.

## Not verified

Same as before: `docker compose up` of the real file, the CI sudo step on GitHub, a real subscription run.
