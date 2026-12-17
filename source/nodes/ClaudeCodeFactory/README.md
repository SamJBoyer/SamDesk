# Claude Code Factory

Runs the **Claude Code CLI** inside the canvas container, paid by the owner's
**Claude subscription** (not the API). It is the back-end half of
ClaudeCodeFactory (#555, project #548). Cursor is not involved: the agent loop is a
local process, and the agent opens its own pull request with `gh`.

This package is the back-end only (`ClaudeCodeManager/`). The node itself (view,
model, board, `SamDesk.nodes` entry point, `pyproject.toml`) comes with its own
issue, so the folder is not discovered as a node yet and holds no `API.md`.
`secrets.yaml` and `parameters.yaml` are already here for that node.

Read `source/nodes/CursorCloudFactory/README.md` first. This back-end is
`CloudFactoryManager` with a different runtime and wire, the way
`CursorRemoteFactory` is (`CloudRemoteManager` + `wire/remote.py`).

## Halves

| Part | What it does |
|------|--------------|
| `manager.py` | `ClaudeCodeManager(CloudFactoryManager)`: `runtime=` seam, `wire.claude_code` in place of `wire.cloud`, `MAX_AGENTS`, the pid and session on `CLAUDECODERUN`, a `detail` on every failure |
| `runtime.py` | `ClaudeCodeFactory`, an `AgentFactory` (launch, poll, cancel) over a process |
| `workspace.py` | the child environment, running as `agent`, pid liveness, `run.json` |
| `stream.py` | stream-json events to trace records, and what the factory learns from them |
| `__main__.py` | `python -m ClaudeCodeManager` (`run`, `runs`, `doctor`) |
| `samdesk_contracts/wire/claude_code.py` | `CLAUDECODERUN:<run_key>`, `CLAUDECODEQUEUE:<input_id>`, `CLAUDECODEQUEUEMETA:<input_id>`; the settlement is the shared `CLOUDSETTLED` / `CLOUDFINISHED` |

Reused unchanged from `CloudFactoryManager` (issues #552, #553, #554): the persistent
held line and its retry state, the `CLOUDLAUNCHING` mark, settled-row claims, the
stop-then-record handoff, `Closes #N` linking, the model helpers
(`model_for_provider`). `CloudFactoryManager` now picks the queue key names from
`self.wire`, so `CLAUDECODEQUEUE` does not collide with `CLOUDQUEUE`.
`samdesk_contracts.wire.claims.issue_claims` reads `CLAUDECODERUN:*` and
`CLAUDECODEQUEUE:*` as well, so Issue Selector does not send a second agent at a
ticket Claude Code has.

## Auth order (the subscription, not the API)

The child environment is built from scratch (`workspace.child_env`) and is exactly:

`CLAUDE_CODE_OAUTH_TOKEN`, `GH_TOKEN`, `HOME` (a per-run directory), `PATH`,
`GIT_TERMINAL_PROMPT=0`.

`ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` are never passed: the CLI prefers an API
key to the OAuth token and would silently bill the API. An empty
`CLAUDE_CODE_OAUTH_TOKEN` refuses the launch (`startup_error`); there is no fallback.
No `SAMDESK_*`, no `REDIS_URL`. Values come from `get_secret` only and never reach a log,
the argv, Redis, or a trace (`TraceFile` redacts; git/CLI error text is scrubbed). The
process runs as the unprivileged `agent` user (uid 1001, from the image) when the
back-end is root; `/run/secrets` is root-only, so `agent` cannot read it.

## One order

1. **Workspace.** `git clone` of `repo_url` into `$AGENT_WORKDIR/<order_id>` (a named
   volume, `agent` owned). `HOME` is `$AGENT_WORKDIR/.home/<order_id>`, with a
   `.gitconfig` (identity, `gh auth git-credential` as the credential helper: the token
   is read from `GH_TOKEN`, never put in a URL).
   - **New order:** base is the order's `ref`, or the first remote head of `dev, agents,
     master, main` (`choose_base_branch`, same error as CursorCloudFactory, naming
     those four). The branch is `samdesk/issue-<n>-<first 8 of the order id>`
     (`samdesk/order-<id>` with no ticket), cut from `origin/<base>`.
   - **Fix order** (`fixes_pr` set, or a `ref` that is not a base branch): that branch is
     checked out. It never opens a pull request; the prompt says so.
2. **Pictures.** `resolve_issue_pictures` as for Cursor, written to
   `<workspace>/.samdesk/pictures/picture-<n>.<ext>`. The prompt names the paths; Claude
   reads them with its Read tool.
3. **Process.** `claude -p <prompt> --output-format stream-json --verbose --model <id>
   --permission-mode bypassPermissions --max-turns <MAX_TURNS> --session-id <uuid>`,
   started with `start_new_session=True` (its own process group, detached: a restart of
   this back-end does not stop it), stdout appended to `.samdesk/events.jsonl`, stderr
   to `.samdesk/stderr.log`. The prompt is also kept in `.samdesk/prompt.txt`. One over
   100 KB goes in on stdin (an argument is capped at 128 KiB by the kernel; that path is
   not exercised by the tests). `.samdesk/` is in the clone's `.git/info/exclude`.
   `--session-id` is a UUID the back-end picks, so the session id is known before the
   process runs and is stored on `CLAUDECODERUN` (`run_id` / `session_id`) with the `pid`.
4. **Prompt.** The work order (`prompt_for`, shared with Cursor), then fixed instructions:
   commit on the branch, `git push -u origin <branch>`, and for a new order
   `gh pr create --base <base> --head <branch>` with `Closes #<n>` once in the body; for
   a fix, push only. End with the PR URL on its own line (not trusted, see below).
5. **Model.** The MODEL cable (`anthropic:<id>`, #554): `model_for_provider(value,
   "anthropic")`. Blank, or the WORK default `auto`, means `claude-sonnet-5-5`. A bare
   (Cursor) model is a non-retryable `startup_error` naming the provider.

## Finishing

When the process exits, `poll` decides. The agent's text is never trusted for the URL: the
pull request is looked up with `GET /repos/{o}/{r}/pulls?head=<owner>:<branch>&state=all`
(`GH_TOKEN`), by the branch the back-end chose. A failed lookup is an `AgentRunError`:
the order stays running and the next poll asks again, because "no pull request" is never
concluded from a failed call.

| What happened | Outcome |
|---|---|
| exited, a PR exists for the branch (any exit code; a non-success `result` is logged) | `finished` with `pr_url` (via the shared handoff: `Closes #N` is added only if the body lacks it, then `CLOUDSETTLED`) |
| fix order, the remote branch moved past its launch commit | handoff on the existing pull (stored on the hash, as for Cursor); no new PR, no `Closes` |
| fix order, no new commit on the remote | `error`: `fix produced no new commits on <branch>` |
| new order, no PR, branch pushed | `error`: `branch <b> was pushed but no pull request exists` |
| new order, no PR, nothing pushed | `error`: `no pull request and nothing pushed to <b>` |
| the result (or a `rate_limit_event`) reads as the subscription's usage limit | `error`: `Claude usage limit: <text>` |
| a 401 / `authentication_failed` result | `error`: `Claude authentication failed ...` |
| exited with no terminal `result` event | `error`: `claude exited without a result ...; not relaunching` |
| over `RUN_TIMEOUT_MIN` | the group is stopped, then `error`: `timed out after N min` |

The reason is the `detail` field on the `CLOUDSETTLED` row and `CLOUDFINISHED` entry.
"Finished means stopped" holds by construction: the process has exited. A group that
still has members (a dev server the agent started) is killed with SIGKILL once its
leader is gone, only while the group still exists (`/proc`), so a recycled pid is never
signalled.

## Restart and reattach

State is `<workspace>/.samdesk/run.json` (pid, the pid's start time from `/proc`, byte
offset into `events.jsonl`, branch, base, launch commit, start time, stream summary),
written before the process is spawned and again once the pid is known.

- **Pid alive** (and the same process: a changed start time means the pid was reused):
  `poll` reads `events.jsonl` from the stored offset. Events already traced are not
  traced again.
- **Pid gone, no terminal `result` event:** `error`. **Never relaunched**: a second launch
  would open a second pull request. The same holds for a state file with `spawning`
  and no pid (a crash between the two writes), for a missing state file, and for a
  workspace that already has a `run.json` (`launch` refuses it).
- A launch that fails **before** the process starts (clone failure, bad ref, missing
  binary) leaves no `run.json`; the half-made workspace is removed and the retry
  (bounded, 3 attempts, from `CloudFactoryManager`) starts clean.

## Cancel / abort

`runtime.cancel`: SIGTERM to the process group, then SIGKILL after `term_grace` (10 s),
then it checks the pid is gone for 5 s more. It raises `AgentRunError` if it is not, so
the manager keeps `cancel_pending` and retries; nothing is settled for a process that
may still push.

## Queue and limits

| Parameter | Default | |
|---|---|---|
| `MAX_AGENTS` | 1 | live runs per member. An order launches only when it is the oldest waiting and a slot is free. The rest wait, first in first out, in `CLAUDECODEQUEUE:<input_id>`, recovered on restart (only orders that reached it) |
| `RUN_TIMEOUT_MIN` | 60 | a run older than this is stopped and reported |
| `MAX_TURNS` | 200 | passed as `--max-turns` |

## Errors

`startup_error` (never started): `AgentStartupError`, retryable up to three attempts: no
`CLAUDE_CODE_OAUTH_TOKEN` or `GH_TOKEN`, missing binary, `AGENT_WORKDIR` unset, clone
failure, a ref that does not exist, no base branch. Not retryable: a model that belongs to
another provider. `error` (started, then failed): everything in the table above.

## Traces

Stream events map onto AGENTTRACE records (`stream.translate`), filed by the Engine as
`output/Traces/<graph>/issue-<n>/cc-<order_id>.jsonl` like the Cursor factories, with
short `AGENTLOG` lines.

| Stream event | Record kind |
|---|---|
| (launch) | `run` (prompt, model, branch, base) |
| `system/init` | `init` |
| `system/api_retry` | `error` (stage `api_retry`) |
| `assistant` text block | `assistant` |
| `assistant` thinking block | `thinking` |
| `assistant` tool_use block | `tool_call` (name, id, input) |
| `user` tool_result block | `tool_result` (clipped to 4000 characters) |
| `result` | `usage`, `cost` (USD, duration, turns), `result` |
| `rate_limit_event` | `rate_limit` |
| (finish) | `error` (stage `finish`, the failure detail) |

## `python -m ClaudeCodeManager`

- `run` (default): the WORK poller.
- `runs`: the live `CLAUDECODERUN` rows.
- `doctor [--no-run] [--model ID]`: secrets set (names only), `AGENT_WORKDIR`, the `agent`
  user, the binary, `claude --version`, `git`/`gh`, `claude auth status`, and a one-turn
  dry run (`Reply with the single word OK.`, `--max-turns 1`; it spends a little
  subscription usage, `--no-run` skips it). Exit status is nonzero on any failure.

## Verified CLI facts (pinned CLI 2.1.351, checked 2026-12-17)

Checked by building the `claude-cli` stage of `source/docker/Dockerfile` from this
worktree under a throwaway tag and running the binary as uid 1001 with no account:

- `claude --version` prints `2.1.351 (Claude Code)`.
- `claude --help` lists `-p/--print`, `--output-format <text|json|stream-json>`,
  `--verbose`, `--model`, `--permission-mode` (choices `acceptEdits, auto,
  bypassPermissions, manual, dontAsk, plan`), `--session-id <uuid>`, `--resume`,
  `--allowedTools`, `--append-system-prompt`, `--add-dir`, `--setting-sources`,
  `--no-session-persistence`, `--max-budget-usd`, `--fallback-model`, `--bare`.
- **`--max-turns` is not in `--help` but the CLI accepts it** (an unknown flag exits 1 with
  `error: unknown option`; `--max-turns 2` did not). Whether it is enforced was not
  tested (it needs a real model call).
- As root, `--permission-mode bypassPermissions` exits 1 with
  `--dangerously-skip-permissions cannot be used with root/sudo privileges`. That is why
  the process runs as `agent`.
- With no credential and the command above, the stream is `system/init` (with
  `session_id`, `model`, `cwd`, `tools`, `permissionMode`, `apiKeySource: "none"`,
  `claude_code_version`, many more fields), one `assistant` message
  (`"Not logged in · Please run /login"`, `error: "authentication_failed"`), and a
  `result` (`is_error: true`, `api_error: "no_credential"`, `terminal_reason:
  "api_error"`, `usage`, `total_cost_usd: 0`, `result: <text>`); exit status 1.
  That capture is `tests/fixtures/claude_code/real_no_credential.jsonl`.
- With `CLAUDE_CODE_OAUTH_TOKEN` set to a fake value: `system/init`, two
  `system/api_retry` events (`error_status: 401`, `error: "authentication_failed"`), an
  `assistant` message `Failed to authenticate. API Error: 401 OAuth access token is
  invalid.`, and a `result` with `api_error_status: 401`. So a rejected token is a
  `result` the factory reads as an auth failure, within seconds, not a hang.
- `claude auth status` prints JSON (`loggedIn`, `authMethod`, ...).

**Not verified** (needs a real subscription, which this work did not touch): the
`assistant` content blocks with real `tool_use`, the `user` `tool_result` events, a real
`rate_limit_event`, and the exact `result` text when the usage limit is hit. Those parts
of `stream.py` follow Anthropic's documented schema and are covered by the
**synthetic** `tests/fixtures/claude_code/synthetic_pr_run.jsonl`. The usage-limit match
is a regex over the result text, `api_error_status` 429 and a rejected
`rate_limit_event` (`stream.looks_like_usage_limit`): widen it when a real one is seen.
Prompt-on-stdin for a prompt over 100 KB, and `--max-turns` enforcement, are also unverified.

## Tests

`tests/test_claude_code_factory.py` (headless, POSIX): a fake `claude` shell script emits
stream-json, commits, pushes to a local bare repo, and "opens a pull request" through a
fake GitHub. It covers launch (argv, process group, user), the explicit environment (no
`ANTHROPIC_API_KEY`, `REDIS_URL`, `SAMDESK_*`), finish with and without a PR, a usage
limit, a failed GitHub lookup, fix orders, cancel, SIGKILL after the grace, timeout,
restart with a live and a dead pid, the interrupted launch, no second launch,
`MAX_AGENTS` 1 and 2 with a recovered line, claims, traces, the stream reader on a real
and a synthetic fixture, and the wire. Run as root with an `agent` user it also checks
that the child really runs as `agent`.

## Not done here (follow-ups)

- The node: `claude_code_node.py`, model, view, board, `SamDesk.nodes` entry, `BeSpec`
  with `secrets=("CLAUDE_CODE_OAUTH_TOKEN", "GH_TOKEN")`, and the board's reading of
  `CLAUDECODERUN` / `CLAUDECODEQUEUE` (`runner/factory.py` only reads `CLOUDRUN` /
  `REMOTERUN` / `CLOUDQUEUE`).
- Cleaning up finished workspaces (`$AGENT_WORKDIR/<order_id>` and `.home/<order_id>`
  stay on the volume).
