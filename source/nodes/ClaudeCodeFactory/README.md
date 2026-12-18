# Claude Code Factory

Runs the **Claude Code CLI** on the owner's **Claude subscription** (not the API) for each
work order and follows it to a pull request. The node is a Dear PyGui board over a
back-end (`ClaudeCodeManager/`, #555, project #548). The CLI does not run in the canvas
container: it runs in **agent-host** (`source/agent_host/`, #569), a container with no
network path to the canvas, and the back-end talks to it through files
(`source/contracts/agent-control.md`). The agent opens its own pull request with `gh`; the
back-end finds it on GitHub.

## The node

| | |
|---|---|
| Pins | `TASK` in (work orders from Work Stage or a switch), `MODEL` in (optional, checked not used) |
| Board | three wells like CursorCloudFactory: queued, running, complete. Abort / remove / dismiss. `MAX_DEPTH` rows per well, extra orders scroll. A run whose fix is still pushing shows as running |
| Fields | depth (`MAX_DEPTH`), agents (`MAX_AGENTS`), the node lamp |
| Parameters | `MAX_AGENTS` (1, at most 4: agent-host's slots), `RUN_TIMEOUT_MIN` (60), `MAX_TURNS` (200), `MAX_DEPTH`. `RUN_TIMEOUT_MIN` and `MAX_TURNS` have no field: set them with `set_parameters`; the saved graph keeps them |
| Secrets | `secrets.yaml` names `GH_TOKEN` only: the back-end looks up the agent's pull request with it. `CLAUDE_CODE_OAUTH_TOKEN` and `AGENT_GH_TOKEN` are agent-host's, never the canvas's |
| Actions | `LIST_QUEUED_ORDERS`, `LIST_RUNNING_CLOUD_AGENTS`, `ABORT_CLOUD_AGENT` (external, destructive), `REMOVE_QUEUED_ORDER` (external, destructive), `LIST_COMPLETED_ORDERS`, `DISMISS_COMPLETED_ORDER`. See `API.md` |
| Title hue | rose `(150, 36, 108)` / hover `(220, 78, 168)`: apart from the purple Cursor factories and the teal Claude Cloud Factory |

Layout: `claude_code_node.py` (the `SamDesk.nodes` entry, discovered through `pyproject.toml`),
`claude_code_model.py` (the board model on `samdesk_contracts.runner.factory.FactoryModel`, no
Dear PyGui), `claude_code_actions.py` (pins and actions as data), `claude_code_frontend/app.py`
(the view, a `CursorCloudFactoryFE` subclass), `ClaudeCodeManager/` (the back-end).

**The MODEL pin.** A cabled model that is not `anthropic:<id>` (a Cursor id) is refused:
the pin label turns red, the node lamp is red and the canvas log says why. A blank pin or a
cut cable clears it. What launches is the order's own model (Work Stage); an order whose
model belongs to another provider fails at launch as a startup error.

**Why an order failed.** The back-end writes a `detail` on the `CLOUDSETTLED` row of every
`error` and `startup_error`. The board shows it on the failed row's tooltip, and
`LIST_COMPLETED_ORDERS` returns it as `reason`. The ones to expect:

| Reason starts with | Meaning |
|---|---|
| `Claude usage limit:` | the subscription's limit; the text after it is the CLI's own wording, marked as agent output |
| `agent-host is not running` | no fresh heartbeat in `agent-control` (container stopped, or the egress filter is not installed, so the runner takes no jobs) |
| `AGENT_GH_TOKEN is not set` | agent-host has no GitHub token for the agent |
| `CLAUDE_CODE_OAUTH_TOKEN is not set` | agent-host has no subscription token |
| `Claude authentication failed` | the OAuth token was rejected: make a new one |
| `timed out after N min`, `stopped at the turn limit`, `no pull request ...` | see "One order" |

The node lamp also goes red, with the reason on its tooltip, while agent-host has no fresh
heartbeat or reports `egress` other than `filtered` (read from `agent-control/heartbeat`;
the check is skipped when the runner has no `agent-control` volume).

## Setup

1. **A Claude subscription** (Pro or Max) on the account whose usage should pay. This
   factory never bills the API.
2. **`CLAUDE_CODE_OAUTH_TOKEN`**: on a computer logged in with that subscription run
   `claude setup-token` and store the token as `CLAUDE_CODE_OAUTH_TOKEN` in the 1Password
   `SamDesk` vault (item name rule `op://SamDesk/<NAME>/credential`, see
   `source/secrets.op.env`). It is mounted into **agent-host only**.
3. **`AGENT_GH_TOKEN`**: a **fine-grained** GitHub personal access token limited to the target
   repositories, with Contents and Pull requests read and write and nothing else (no
   Workflows, no Administration). Store it as `AGENT_GH_TOKEN`. agent-host only; the
   agent sees it as `GH_TOKEN`. The canvas keeps its own `GH_TOKEN` (the pull request lookup).
4. **The agent-host service** (`source/agent_host/README.md`): `docker compose up` starts it
   with the canvas. Check it with
   `docker compose exec agent-host python3 -m agent_host doctor [--no-run]` and, from the
   canvas side, `python -m ClaudeCodeManager doctor`.
5. Drop the node, cable `TASK` from Work Stage, and optionally cable a Model node set to an
   Anthropic model.

**Never set `ANTHROPIC_API_KEY` for this factory.** Claude Code prefers an API key to the
subscription token when both exist, so a stray `ANTHROPIC_API_KEY` in the agent's environment
would bill the API and ignore the subscription. agent-host's secret list does not contain it
and the runner builds the child environment from a short allow-list; `ANTHROPIC_API_KEY` is
the secret of ClaudeCloudFactory (Managed Agents, billed per token), not of this node.

## The back-end

Read `source/nodes/CursorCloudFactory/README.md` first. This back-end is
`CloudFactoryManager` with a different runtime and wire, the way `CursorRemoteFactory` is
(`CloudRemoteManager` + `wire/remote.py`). Read `source/agent_host/README.md` for the other
half and for what is isolated from what.

## Parts

| Part | What it does |
|------|--------------|
| `manager.py` | `ClaudeCodeManager(CloudFactoryManager)`: `runtime=` seam, `wire.claude_code` in place of `wire.cloud`, `MAX_AGENTS`, the pid / events offset on `CLAUDECODERUN`, a `detail` on every failure |
| `runtime.py` | `ClaudeCodeFactory`, an `AgentFactory` (launch, poll, cancel) that is a client of agent-control and of GitHub REST |
| `control.py` | the canvas side of agent-control: job write, cancel, state and events read, heartbeat |
| `stream.py` | stream-json events to trace records (clipped), and what the factory learns from a stream |
| `__main__.py` | `python -m ClaudeCodeManager` (`run`, `runs`, `doctor`) |
| `samdesk_contracts/wire/claude_code.py` | `CLAUDECODERUN:<run_key>`, `CLAUDECODEQUEUE:<input_id>`, `CLAUDECODEQUEUEMETA:<input_id>`; the settlement is the shared `CLOUDSETTLED` / `CLOUDFINISHED` |

Reused unchanged from `CloudFactoryManager` (#552, #553, #554): the persistent held line
and its retry state, the `CLOUDLAUNCHING` mark, settled-row claims, the stop-then-record
handoff, `Closes #N` linking (`link_pr_to_issue` adds it only when the body lacks it), the
model helpers (`model_for_provider`). `CloudFactoryManager` takes its queue key names from
`self.wire`, so `CLAUDECODEQUEUE` does not collide with `CLOUDQUEUE`.
`samdesk_contracts.wire.claims.issue_claims` also reads `CLAUDECODERUN:*` and
`CLAUDECODEQUEUE:*`, so Issue Selector does not send a second agent at a ticket Claude Code
has.

## What this process does and does not do

- It runs **no git and no `claude`** and has no `subprocess`. It never has
  `CLAUDE_CODE_OAUTH_TOKEN` (agent-host's secret alone) nor `AGENT_GH_TOKEN` (the agent's own
  GitHub token, agent-host's alone) and never `ANTHROPIC_API_KEY` for Claude. Its only credential
  here is `GH_TOKEN`, used for GitHub REST (branches, pulls, the `Closes #N` link).
- It reads **nothing an agent can write**: only `agent-control` (the runner's state, events and
  stderr, its own job files) and GitHub's API.
- A state file, an event line or a stderr tail is used only as text or as a number it
  compares; none is a path, a pid to signal, or a URL to trust. The pull request URL comes
  from GitHub.
- **Everything the agent printed is untrusted.** It shares the CLI's uid and can write into the CLI's
  stdout itself, and it holds both tokens in its environment. The runner redacts them before anything
  reaches the volume; this side redacts again (its own `GH_TOKEN` in every form, and anything shaped
  like a GitHub or Anthropic credential) before it parses a line, so no trace, log or Redis field can
  carry one. Lines are parsed defensively: a depth check first, then `json.loads` under `except
  Exception` (a line of 200,000 `[` raises `RecursionError`), the bad line counted in
  `AgentControl.skipped` and passed over. One run's exception can never stop a poll pass (`poll`
  only raises `AgentRunError`, and the manager contains its own steps per run). At most 4000
  trace records are written per run (then one `trace_capped` record). Text of the agent's that ends up in a
  label is clipped, stripped of control characters and marked `[agent output: '...']`, so an
  orchestrator reading a detail can tell SamDesk's words from the agent's. A forged line can change a
  label and nothing else: the verdict is GitHub's.

## One order

1. **Launch.** Checks `GH_TOKEN`, the model, that agent-host has a fresh heartbeat, then asks
   GitHub for the base: the order's `ref`, or the first existing of `dev, agents, master, main`
   (`choose_base_branch`: the same error that names the four). A **fix order** (`fixes_pr`, or a
   `ref` that is not a base branch) must name an existing branch; its head sha is the "before".
   It composes the prompt and writes **one job file**: `jobs/<order_id>.json` (temp file then
   `link`, so it cannot replace one). The branch is `samdesk/issue-<n>-<8 of the order id>`;
   `{HOME}` and `{WORKSPACE}` in the prompt are filled by the runner. The title and body are not
   in a shell string: the runner writes them to `{HOME}/pr-title.txt` and `{HOME}/pr-body.md`, and
   the prompt says to use `--title "$(cat {HOME}/pr-title.txt)" --body-file {HOME}/pr-body.md`.
   The registry row (`CLAUDECODERUN`) is written **before** the job.
2. **Never twice.** A job file, a claimed job or a run record (`runs/<order_id>/`) means the order was
   launched: the runtime refuses to write another job, whatever else is true (a crash after the
   job was written, a re-offer, a lost registry row). Recovery reads `runs/`. The manager's
   `CLOUDLAUNCHING` mark does the same from the Redis side.
3. **Follow.** `poll` reads `runs/<id>/state.json`. While it is `starting`/`running` the order is
   running; new lines of `events.jsonl` go to the trace in bounded chunks (the offset is on the
   run hash, so a restart neither misses nor repeats lines). A job that is still in `jobs/` or
   `claimed/` is running too (waiting for a slot). agent-host being down never gives an order up.
4. **Settle.** When the run is over, **GitHub is asked before any error verdict**:
   - a new order: the pull request whose head is the branch;
   - a fix order: whether the branch's head moved past the "before" sha (and the pull is found by
     its head, or the manager fills it from `fixes_pr`).

   If there is one, the order is `finished` with it (even after a timeout, an agent-host restart,
   a crash or no `result`), so a re-offer cannot open a duplicate. Otherwise `error` with a reason
   (below). A failed GitHub call raises, the order stays running, and the next poll asks again:
   "no pull request" is never concluded from a failed call. A runner `startup_error` (the CLI was
   never started: bad job, clone failure, no token in agent-host) is a `startup_error`.
5. **Cancel.** Writes `cancel/<order_id>` and waits up to 4 s for the runner to confirm that every
   process of the slot user is gone (SIGKILL by uid, so a `setsid` escape does not survive). No
   confirmation raises, and the manager keeps the order open (`cancel_pending`) and retries.
   Nothing slow happens on the manager loop: GitHub calls have short timeouts, a picture
   resolve has a 10 s budget (a plain https URL is fetched by the runner, not here), events
   are read in 2 MB chunks.

| What happened | Outcome |
|---|---|
| a PR exists for the branch (any end) | `finished` with `pr_url` (shared handoff: `Closes #N` only if missing) |
| fix order, the branch head moved | handoff on the existing pull (stored on the hash, as for Cursor) |
| fix order, nothing pushed | `error`: `fix produced no new commits on <branch>` |
| no PR, branch pushed | `error`: `branch <b> was pushed but no pull request exists` |
| no PR, nothing pushed | `error`: `no pull request and nothing pushed to <b>` |
| the CLI's own `result` is a usage-limit error | `error`: `Claude usage limit: <text>` (a label) |
| a 401 / `authentication_failed` result | `error`: `Claude authentication failed ...` |
| `error_max_turns` | `error`: `stopped at the turn limit (MAX_TURNS n)` |
| ended with no `result` | `error`: `claude exited without a result (exit n); not relaunching` + stderr tail |
| agent-host timed it out / restarted | `error` (`timed out after N min`, `agent-host restarted ...`) |

The reason is the `detail` on the `CLOUDSETTLED` row and `CLOUDFINISHED` entry.

**Usage limit** (a label, not a verdict): matched only in the CLI's own terminal `result`
(`is_error` with `api_error_status` 429, or its limit wording on a result that ended on an API
error) or a rejected `rate_limit_event`. A 429 `api_retry` is remembered only until the run
produces anything else (the CLI retries those), and counts only when the run then died with no
result. An error that merely mentions a GitHub or tool rate limit is not the label.

## Queue and limits

| Parameter | Default | |
|---|---|---|
| `MAX_AGENTS` | 1 | live runs per member (at most 4, the runner's slots). An order launches only when it is the oldest waiting and a slot is free. The rest wait, first in first out, in `CLAUDECODEQUEUE:<input_id>`, recovered on restart (only orders that reached it) |
| `RUN_TIMEOUT_MIN` | 60 | in the job; agent-host stops a run past it |
| `MAX_TURNS` | 200 | in the job, passed as `--max-turns` |

## Errors

`startup_error` (never started): no `GH_TOKEN`; agent-host not running (no fresh heartbeat);
a base or fix branch that does not exist; no base branch; the repository not on GitHub; a model
that belongs to another provider (not retryable); a job file that could not be written. The
runner adds: no `CLAUDE_CODE_OAUTH_TOKEN` or no `AGENT_GH_TOKEN` in agent-host (the job is refused with
that name in the reason), a clone that failed, a bad job, no healthy slot. Retryable ones go through
`CloudFactoryManager`'s bounded retry (3 attempts) **at launch**, which is safe because no job
exists yet; anything after the job is written is `error`, never a retry.

## Traces

Stream events map onto AGENTTRACE records (`stream.translate`), filed by the Engine as
`output/Traces/<graph>/issue-<n>/cc-<order_id>.jsonl` like the Cursor factories, with short
`AGENTLOG` lines. Large values are clipped: a string in a tool call's input to 2000 characters
and the input to 8000, a tool result to 4000, text and thinking to 20000. The graph and issue for
the trace file come from the job's `meta`.

| Stream event | Record kind |
|---|---|
| (launch) | `run` (prompt, model, branch, base) |
| `system/init` | `init` |
| `system/api_retry` | `error` (stage `api_retry`) |
| `assistant` text / thinking / `tool_use` | `assistant` / `thinking` / `tool_call` |
| `user` tool_result | `tool_result` |
| `result` | `usage`, `cost` (USD, duration, turns), `result` |
| `rate_limit_event` | `rate_limit` |
| (runner) `samdesk_truncated` | `error` (stage `truncated`) |
| (finish) | `error` (stage `finish`, the failure detail) |

## `python -m ClaudeCodeManager`

- `run` (default): the WORK poller. `runs`: the live `CLAUDECODERUN` rows.
- `doctor`: the agent-control volume, `GH_TOKEN`, agent-host's heartbeat and what it reports in
  `info.json` (CLI version, egress filter, secrets as booleans). The CLI auth check and a
  one-turn dry run are agent-host's: `docker compose exec agent-host python3 -m agent_host doctor`.

## Verified CLI facts (pinned CLI 2.1.351, checked 2026-12-17)

Checked in a throwaway container built from `source/agent_host/Dockerfile`, as an unprivileged
user. A real model call was **never** made: no subscription or API credential was used. Where a
model reply was needed, the CLI ran against a **local mock of the Messages API**
(`ANTHROPIC_BASE_URL`, a fake key, that container only), which still exercises the CLI's own
event stream, tool execution and turn counting.

- `claude -p` with **no prompt argument reads the prompt from stdin** (the mock saw the whole
  multi-line text as the user message). `claude --help` lists `--output-format`, `--verbose`,
  `--model`, `--permission-mode` (`bypassPermissions` among the choices), `--session-id <uuid>`,
  `--max-budget-usd`, `--no-session-persistence`. `--max-turns` is not in `--help` but is accepted
  **and enforced**: with `--max-turns 2` against a model that always calls a tool, the stream ends
  with a `result` of `subtype: error_max_turns`, `terminal_reason: max_turns`, `is_error: true`,
  exit status 1.
- As root `bypassPermissions` exits 1 (`--dangerously-skip-permissions cannot be used with
  root/sudo privileges`), which is why the CLI runs as an unprivileged slot user.
- Real events (fixture `real_tool_loop_mock_api.jsonl`): `system/init` (with `session_id`,
  `model`, `tools`, `apiKeySource`, `claude_code_version`, ...), `assistant` (a `tool_use`
  block; the event also carries `wire_tool_inputs`), `user` (a `tool_result` block, plus
  `tool_use_result` and `tool_result_meta`), and `result` with `usage`, `total_cost_usd`,
  `modelUsage`, `num_turns`, `terminal_reason`, `subtype`. **`type` is the last key of a `result`
  event, not the first**: nothing may look for it at the start of the line.
- With no credential (fixture `real_no_credential.jsonl`): `system/init`, one synthetic
  `assistant` message (`Not logged in`, `error: "authentication_failed"`), a `result` with
  `is_error: true`, `api_error: "no_credential"`, `terminal_reason: "api_error"`; exit 1. With
  a rejected OAuth token: two `system/api_retry` events (`error_status: 401`), an `assistant`
  `Failed to authenticate. API Error: 401 ...` and a `result` with `api_error_status: 401`.
- `claude auth status` prints JSON (`loggedIn`, `authMethod`, ...). `gh pr create` has `--title`,
  `--body`, `--body-file`; it has **no** `--title-file`, hence the `$(cat ...)` in the prompt.

**Not verified** (needs the subscription, which this work did not touch): a real
`rate_limit_event`, and the exact wording of the usage-limit `result`. The synthetic fixture
`synthetic_pr_run.jsonl` covers the schema for those; the detection is the narrow regex and the 429
status described above, to be widened when a real one is seen.

## Tests

`tests/test_claude_code_factory.py` (headless, no root, no Docker): `FakeRunner` plays agent-host
(files in a temporary agent-control), a fake GitHub, an in-memory Redis. It covers the job
(and that nothing local runs), the never-twice rule (job, claimed, run record, crash then
re-offer), heartbeat and secret refusals, model and base branch, pictures, following and the
event offset across a restart, clipping and bounded reads, every finish and error row, the
GitHub-first rule for each way a run can end badly, fix orders, cancel (confirmed, not confirmed,
already over), `MAX_AGENTS`, claims, the usage-limit label, the stream reader on the real and
synthetic fixtures, doctor, the wire. `tests/test_agent_host_e2e.py` (root and the slot users, as
`test_agent_host.py`) runs the real runner with a fake `claude` script and this runtime together,
including `kill -9` of the runner while an agent runs.

## The node's tests

`tests/test_claude_code_node.py` (headless; needs the test Redis): the model contract, the
MODEL pin, the parameters, the agent-host check, and the board over the real
`ClaudeCodeManager` and runtime with a fake runner and a fake GitHub (an order in, a PR out,
the board settles; a second order waits for a slot; usage limit, missing `AGENT_GH_TOKEN`,
agent-host down; abort; remove). `tests/test_claude_code_view.py` (`canvas`): the widgets,
the same flow through the canvas harness, the red MODEL label, the agents field, and
`list_catalog` / MCP exposure. `tests/test_external_action_flags.py` classifies the actions.
