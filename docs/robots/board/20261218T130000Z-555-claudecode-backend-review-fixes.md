# ClaudeCodeFactory back-end: security review fixes (canvas side)

## Issue

#555, PR #568 (`claude/555-claudecode-backend`). The independent security review's fixes for the runner are in `20261218T120000Z-569-agent-host-review-fixes.md` (PR #570, merged into this branch). This card is the canvas side.

## What changed

- **B1, credentials in traces.** `control.redact_bytes`: the canvas's own `GH_TOKEN` (exact, base64 in all alignments, URL-encoded) and anything shaped like a GitHub or Anthropic credential are removed from every events line **before** it is parsed, so no trace, AGENTLOG line, Redis field or detail carries one. (The agent's own tokens never reach the canvas: the runner removes them first.)
- **B2, hostile lines.** `AgentControl.read_events` and `stream.parse_line` check nesting depth before `json.loads` and parse under `except Exception` (a line of 200,000 `[` raises `RecursionError`): the line is skipped and counted in `AgentControl.skipped`, and the offset moves past it. `ClaudeCodeFactory.poll` turns anything unexpected into an `AgentRunError`; `ClaudeCodeManager` contains `_apply_state`, `_retry_cancel`, `_honor_reject` and `_honor_failure` per run, so one run's exception cannot starve the others (the base loop only catches `AgentError`). At most 4000 trace records per run (`trace_capped`, the count is kept on the run hash). The verdict stays GitHub's: a forged line changes a label only.
- **Agent text in labels** is clipped, stripped of control characters, redacted and marked `[agent output: '...']` (`agent_text`), in details, CLOUDSETTLED, logs, and the stderr tail.
- `doctor` reads `AGENT_GH_TOKEN` from the runner's `info.json`; the README states that the canvas never holds `CLAUDE_CODE_OAUTH_TOKEN` or `AGENT_GH_TOKEN`.

## Tests

`tests/test_claude_code_factory.py` now 50: token redaction (every encoding, shapes), the nesting bomb (skipped, counted, offset moves on, not re-read), one run's exception in `_settle` and in `_apply_state` while the others settle, the trace cap, agent text marking and clipping. `tests/test_agent_host_e2e.py` (the real runner with this runtime, including the `kill -9` of the runner) and `tests/test_agent_host.py` pass as root with the slot users. Related suites pass against a private Redis. Not run: canvas tests (CI is the gate).

## Not verified

Same as the first card, plus: nothing was run against the real subscription, and the CI sudo step has not run on GitHub.
