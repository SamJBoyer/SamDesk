# ClaudeCodeFactory back-end: the Claude Code CLI on subscription usage, through agent-host

## Issue

#555 (project #548, Claude factories, wave 2). Branch `claude/555-claudecode-backend`, PR #568 into `dev`. Closes #555. Built on #569 (agent-host, PR #570, merged into this branch): the first version of this PR ran the CLI in the canvas container, and its review (blockers 1 to 3: the agent reaching Redis and MCP on loopback, the root manager trusting files in an agent-owned clone, root following agent-planted symlinks) is answered by moving the agent out. Back-end only: the node (view, model, board, entry point) is a later issue.

## What it is

`source/nodes/ClaudeCodeFactory/ClaudeCodeManager/`: `ClaudeCodeManager(CloudFactoryManager)` over a runtime (`ClaudeCodeFactory`) that is a client of agent-host: it writes `agent-control/jobs/<order_id>.json`, writes `cancel/<order_id>`, reads `runs/<order_id>/state.json` and `events.jsonl`, and asks GitHub REST (the manager's own `GH_TOKEN`) for the branch, the pull request and the branch head. No git, no `claude`, no `subprocess`, no `CLAUDE_CODE_OAUTH_TOKEN` in the canvas, nothing read from a path an agent can write. Wire: `samdesk_contracts/wire/claude_code.py` (`CLAUDECODERUN:<run_key>`, `CLAUDECODEQUEUE:<input_id>`, `CLAUDECODEQUEUEMETA`; outcome on the shared `CLOUDSETTLED` / `CLOUDFINISHED`, with an extra `detail`). `README.md` in that folder is the reference.

## Review items, and where they are answered

- **GitHub before any error verdict** (timeout, killed, agent-host restarted, no `result`, max turns, survivors): a PR on the branch settles the order `finished`; for a fix, the branch head moving does. A failed lookup raises and is retried, never concluded. Tests: parametrized for each ending, with and without a PR, and a real `kill -9` of the runner in `test_agent_host_e2e.py`.
- **Write job, crash, re-offer:** a job file, a claimed job or a `runs/<id>/` means launched; `write_job` uses `link` so it cannot replace one, `launch` refuses, the registry row is written before the job, and the inherited `CLOUDLAUNCHING` mark settles a lost launch as `launch-unknown`. Tests: crash with and without the mark, only a run record, only a claimed job.
- **Nothing slow on the manager loop:** GitHub calls use `human_gate`'s 15 s timeout, picture resolving has a 10 s budget on a worker thread (a plain https URL is fetched by the runner, a private attachment inline with a 6 s timeout, 4 pictures at most), events are read in 2 MB chunks, `cancel` waits 4 s at most.
- **Caches and traces:** `_traces` and `_progress` are dropped when a run settles or is cancelled; the events offset and a small stream summary live on the run hash, so a restart neither repeats nor misses lines; `tool_call.input` is clipped (2000 per string, 8000 total), tool results to 4000, text to 20000; lines over 512 KB are skipped and the runner already caps them at 256 KB.
- **Usage limit:** a 429 `api_retry` is only "pending" until the run produces anything else; the label comes only from the CLI's own `result` (`is_error` with status 429, or its limit wording on a result that ended on an API error) or a rejected `rate_limit_event`; the pattern lost its generic "rate limit" and "too many requests" alternatives, so a GitHub error that mentions one is not the label. Still only a label.
- **Nits:** the title and body are files in the run's home (`--title "$(cat {HOME}/pr-title.txt)" --body-file {HOME}/pr-body.md`; `gh pr create` has no `--title-file`), the prompt arrives on stdin, `order_id` is validated (`[A-Za-z0-9_-]{1,64}`) on both sides.
- **Shared code:** `CloudFactoryManager` takes its queue key names from `self.wire`, and `issue_claims` also reads `CLAUDECODERUN:*` / `CLAUDECODEQUEUE:*` (unchanged from the first version, with its test).

## Verified against the pinned CLI (2.1.351)

Offline in a throwaway container built from `source/agent_host/Dockerfile`, as an unprivileged user, against a local mock of the Messages API (fake key; no call to Anthropic; the owner's subscription was never touched): `claude -p` reads the prompt from stdin; `--max-turns` is enforced (`error_max_turns`, `terminal_reason: max_turns`); real `assistant` `tool_use`, `user` `tool_result` and `result` events (fixture `real_tool_loop_mock_api.jsonl`); the `result` event does not start with `"type"`. That last one broke an assumption of the first version (and a draft of the runner), which is why `result` is now found by JSON, not by prefix. Earlier captures (no credential, a rejected token) are `real_no_credential.jsonl`. **Not verified:** a real `rate_limit_event` and the real usage-limit result text (synthetic fixture, narrow detection).

## Tests

`tests/test_claude_code_factory.py`: 45, headless, no root, no Docker (a `FakeRunner` writes what the runner writes). `tests/test_agent_host_e2e.py`: 6, the real runner and this runtime together with a fake `claude` script, as root with the slot users: a run to a PR, cancel, a timeout after a PR was opened (finished) and without (error), and a `kill -9` of the runner with an agent alive, a replacement runner recovering, and the canvas settling from GitHub (finished with a PR, error without), with no relaunch. Run in a Linux container as root with the slot users (`test_agent_host.py` + e2e: 21 passed, 1 skipped for `NET_ADMIN`) and `test_claude_code_factory.py` alone as a non-root user. Other suites were not re-run in full here; CI is the gate.

## Follow-ups

- The node and the board reading `CLAUDECODERUN` / `CLAUDECODEQUEUE` (`runner/factory.py` reads only the Cursor names), `BeSpec(secrets=("GH_TOKEN",))`.
- A real subscription smoke run (`docker compose exec agent-host python3 -m agent_host doctor`, then one small order) is still to be done by the owner.
