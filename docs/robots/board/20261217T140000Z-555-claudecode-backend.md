# ClaudeCodeFactory back-end: the Claude Code CLI on subscription usage

## Issue

#555 (project #548, Claude factories, wave 2). Branch `claude/555-claudecode-backend`, PR into `dev`. Closes #555. Back-end only: the node (view, model, board, entry point) is a later issue.

## What it is

`source/nodes/ClaudeCodeFactory/ClaudeCodeManager/`: `ClaudeCodeManager(CloudFactoryManager)` with a new runtime (`ClaudeCodeFactory`, launch / poll / cancel) over `claude -p` run in `$AGENT_WORKDIR/<order_id>` as the `agent` user, plus `samdesk_contracts/wire/claude_code.py` (`CLAUDECODERUN:<run_key>`, `CLAUDECODEQUEUE:<input_id>`, `CLAUDECODEQUEUEMETA:<input_id>`; outcome is the shared `CLOUDSETTLED` / `CLOUDFINISHED`). `README.md` in that folder is the reference: flow, outcomes table, trace mapping, doctor, and the verified CLI facts.

## Rules it keeps

- **Subscription, not API.** Child env is built from scratch: `CLAUDE_CODE_OAUTH_TOKEN`, `GH_TOKEN`, per-run `HOME`, `PATH`, `GIT_TERMINAL_PROMPT=0`. Never `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN`, no `SAMDESK_*`, no `REDIS_URL`. Empty OAuth token refuses the launch (retryable `startup_error`), no fallback.
- **Never a second PR.** `launch` refuses a workspace that has a `run.json`; a pid that is gone with no `result` event is `error` and is never relaunched; a launch interrupted before the pid was recorded is `error`; a failed GitHub lookup does not conclude "no PR". Inherited from #552: `CLOUDLAUNCHING` mark, settled-row check, held line recovery.
- **The URL is GitHub's, not the agent's.** After the process exits the back-end lists pulls by `head=<owner>:<branch>`. `Closes #N` is added by the shared handoff only when the body lacks it.
- **Finished means stopped** by construction (the process exited). A leftover process group is SIGKILLed only while it still has members (`/proc`), so a recycled pid is never signalled.

## Shared code touched

- `CloudFactoryManager`: queue and meta keys come from `self.wire` (`_queue_key`, `_queue_meta_key`; falls back to `wire.remote`). Cursor behavior is unchanged.
- `wire/claims.py` (`issue_claims`): also reads `CLAUDECODERUN:*` and `CLAUDECODEQUEUE:*`, so Issue Selector does not send a second agent at a ticket Claude Code holds. Tested.
- `wire/__init__.py` exports `claude_code`; `source/contracts/redis/README.md` documents the keys, the extra `detail` field on `CLOUDSETTLED` / `CLOUDFINISHED` rows (`parse_cloudfinished` ignores it) and the trace kinds; `tests/conftest.py` adds the node dir to `sys.path`.

## Verified against the pinned CLI (2.1.351)

Built the `claude-cli` stage of the Dockerfile under a throwaway tag, ran as uid 1001 with no account (image and test containers removed afterwards). `--max-turns` is accepted but absent from `--help`; as root `bypassPermissions` is refused (hence `agent`); stream shapes `system/init`, `system/api_retry`, `assistant`, `result` and the no-credential / 401 behavior were captured (`tests/fixtures/claude_code/real_no_credential.jsonl` is real). **Not verified** (needs the subscription): real `tool_use` / `tool_result` events, a real `rate_limit_event` and the usage-limit `result` text, `--max-turns` enforcement, prompt-on-stdin for prompts over 100 KB. Those follow the documented schema and are covered by a **synthetic** fixture; the usage-limit detection is a regex plus HTTP 429 plus a rejected `rate_limit_event`.

## Tests

`tests/test_claude_code_factory.py`, 36 tests, headless, POSIX only (skipped on Windows). A fake `claude` shell script emits stream-json, commits, pushes to a local bare repo and "opens a PR" against a fake GitHub. Launch (argv, own process group, uid), explicit env, no API key, empty token, model provider, base branch and its error, clone failure, missing binary, pictures, finish with PR, `Closes` once, finish without PR, push without PR, usage limit, failed lookup, fix order (no PR, `fixes_pr`, plain non-base `ref`, no new commits, missing branch), cancel, SIGKILL escalation, cancel failure, timeout, restart with live pid and dead pid, interrupted launch, second-launch refusal, `MAX_AGENTS` 1 (FIFO, recovered line, release) and 2, a stray order not recovered, claims, trace mapping, stream reader on both fixtures, wire. Run in a Python 3.13 Linux container twice: as a non-root user (36 passed) and as root with an `agent` user (36 passed, which exercises the real drop to `agent`). Related suites (`test_factory_board_work_list`, `test_cloudremote_flow`, `test_cloudfactory_flow`, `test_wire_contract`, `test_secret_policy`, `test_discovery`, `test_model_provider`, `test_cloud_traces`, `test_dispatch_lockin`, `test_factory_models`) pass against a private Redis on a throwaway container (port 6391). `canvas` tests were not run here (CI is the gate). `up.py` and the owner's containers were not touched.

## Follow-ups

- The node itself, and the board reading `CLAUDECODERUN` / `CLAUDECODEQUEUE` (`runner/factory.py` only reads the Cursor names). Until then a Claude run is invisible on a board but is claimed.
- Workspace cleanup: `$AGENT_WORKDIR/<order_id>` and `.home/<order_id>` stay on the volume after an order.
- When the back-end is root, `.samdesk/` is root-owned so `agent` cannot edit `run.json`, but the directory sits inside `agent`'s checkout and could be renamed. Moving the state outside the workspace would close that; it was not asked for.
