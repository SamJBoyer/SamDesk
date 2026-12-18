# Claude Cloud Factory

Runs coding agents on **Claude Managed Agents** (beta, header
`managed-agents-2026-04-01`) in an Anthropic-hosted `cloud` environment and
hands a pull request back. It is paid in **Anthropic API tokens**
(`ANTHROPIC_API_KEY`, a Console organisation), not by a Claude subscription.
One order in, a GitHub PR out; the factory contract is the same as
CursorCloudFactory's.

This directory holds the whole node: the **back-end** (`ClaudeCloudManager/`,
issue #556), the **model** and the **view** (issue #558), and `API.md`. All of it
is part of project #548.

## Halves

| Half | What it does |
|------|--------------|
| Model (`claude_cloud_model.py`) | The board: queued, running and completed orders read from Redis (`CLAUDECLOUDRUN`, `CLOUDSETTLED`, `CLOUDFINISHED`, `WORK`), the public actions, the MODEL pin check, the budget field and the reason a failed order failed. Runs in the headless graph runner; no Dear PyGui. On `samdesk_contracts.runner.factory.FactoryModel` with `wire = wire.claude_cloud` |
| View (`claude_cloud_frontend/app.py`) | Draws the model's state on CursorCloudFactory's three wells (it subclasses that view) with a budget row above them and a `model` pin. `MAX_DEPTH` reserves that many rows in each well |
| BE (`ClaudeCloudManager/`) | `manager.py`: `ClaudeCloudManager(CloudFactoryManager)`, the shared loop with `wire.claude_cloud` (`CLAUDECLOUDRUN:<session_id>`) and the runtime below. `runtime.py`: launch, poll, cancel. `setup.py`: `setup` and `doctor`. `events.py`: the trace follower. `config.py`: what setup asks Anthropic for. `__main__.py`: `run`, `setup`, `doctor`, `runs` |
| Wire (`samdesk_contracts/wire/claude_cloud.py`) | `CLAUDECLOUDRUN:<session_id>` (same fields as `CLOUDRUN`), `CLAUDECLOUD:CONFIG`, `CLAUDECLOUD:LASTERROR`, `CLAUDECLOUD:REASON:<order_id>`. Documented in `source/contracts/redis/README.md` |

The back-end reuses `CloudFactoryManager` through the `runtime=` seam, as
`CloudRemoteManager` does. That brings the persistent `CLOUDQUEUE` /
`CLOUDQUEUEMETA` line, the `CLOUDLAUNCHING` mark, settled-row claims, the
handoff-then-stop sequence, the post-handoff watch, and `CLOUDSETTLED` /
`CLOUDFINISHED`. The "agent id" the loop passes around is the **session id**
(`sesn_...`).

## The node

Pins (the same contract as CursorCloudFactory, plus one):

- `task` in (required): work orders from Task Stage or a switch. Orders arrive as `WORK:<member_id>`; the back-end listens, the model does not.
- `model` in (optional): checked, not used to launch. A value that is not `anthropic:<id>` (a Cursor id, `cursor:<id>`) is refused: the `model` label turns red with the reason in its tooltip, the node's lamp is red and the canvas log names it, until the cable is cut or carries an Anthropic model. What launches is the model each order carries (Task Stage's MODEL), and an order with a Cursor model is a non-retryable startup error at launch (see Launch).

Board: queued, running and complete wells with `remove`, `abort` and `dismiss`,
the same semantics as CursorCloudFactory (`MAX_DEPTH` rows each). The running
well lists sessions by title; a session that opened its PR stays there as
"PR open - stopping agent" until it is confirmed idle. The lamp of a row is red
for `error`, `startup_error` and `cancelled`.

A session that stops with `budget_reached` is an `error` order, so it sits on the
complete well as failed. Its row's tooltip says why (`failed · budget reached`),
and `LIST_COMPLETED_ORDERS` returns `reason: "budget reached"`. The back-end
writes the reason to `CLAUDECLOUD:REASON:<order_id>` (expires after 7 days) when a
poll reports an error; an order that fails without a session (a startup error)
has none and shows as plain failed.

Parameters: `BUDGET_USD` (the budget field; empty is no cap) and `MAX_DEPTH`
(the number field). `BUDGET_USD` reaches the back-end as a launch parameter, so
it applies to sessions launched after the back-end next starts.
`secrets.yaml` declares `ANTHROPIC_API_KEY` and `GH_TOKEN` only.

`abort` and `remove` are `external` and destructive (`API.md`): abort stops a
paid session, remove refuses an order that would have launched one. Dismiss only
hides a row on this board.

## Billing

Paid in **Anthropic API credits** on a Console organisation (`ANTHROPIC_API_KEY`),
not by a Claude subscription. Managed Agents is **beta** (header
`managed-agents-2026-04-01`) and bills the session **runtime on top of tokens**
(model tokens at list price, plus time the session spends running). An idle
session costs nothing. `BUDGET_USD` is a hard cap per session at list price; the
session stops with `budget_reached` and the order fails as above. With no budget
a runaway session is bounded only by the model's own stopping and the loop's
interrupt, so set one when the graph runs unattended. Account-level faults (a bad
key, "credit balance is too low") are startup errors and are recorded for
`python -m ClaudeCloudManager doctor`.

## Setup (once, never in the launch path)

```
python -m ClaudeCloudManager setup [--model claude-sonnet-5-5]
python -m ClaudeCloudManager doctor
```

(`source/nodes/ClaudeCloudFactory` and `source/nodes/CursorCloudFactory` have to be on
`PYTHONPATH`: the manager reuses `CloudFactoryManager`. Inside the canvas container
they are.)

`setup` needs `ANTHROPIC_API_KEY` and `GH_TOKEN`. It creates or updates, in this
order, and stores the ids in the Redis hash `CLAUDECLOUD:CONFIG`
(`agent_id`, `agent_version`, `environment_id`, `vault_id`, `model`):

1. **Environment** `SamDesk cloud`: `type: cloud`, `networking: limited` with
   `allow_package_managers`, `allow_mcp_servers` and `allowed_hosts`
   `github.com`, `api.github.com`.
2. **Vault** `SamDesk GitHub` holding one `static_bearer` credential for
   `https://api.githubcopilot.com/mcp/`, whose token is `GH_TOKEN`. The token is
   refreshed on every run of setup and is never read back or logged.
3. **Agent** `SamDesk coding agent`: model `claude-sonnet-5-5` (a launch can
   override it per session), a coding-agent system prompt, toolset
   `agent_toolset_20260401` with permission `always_allow` and `web_fetch` /
   `web_search` off, the `github` MCP server, and an `mcp_toolset` that is an
   **allowlist** of two tools, `create_pull_request` and `list_pull_requests`,
   each `always_allow` (an `mcp_toolset` defaults to `always_ask`, which would
   park a session on `requires_action`). The agent cannot merge, edit, close or
   delete anything.

Setup is idempotent: ids come from `CLAUDECLOUD:CONFIG`, then from a lookup by
name (a wiped Redis does not create a second agent), and only then from a
`create`. An existing agent is updated in place with its current `version` (a
change that changes nothing keeps the version; a 409 is retried once). **Nothing
here archives or deletes** an agent, environment, vault or session: those are
irreversible and a human's call. An archived agent or environment is reported,
not replaced.

**Token rotation.** The vault credential is written at setup, but the clone token
is read fresh at every launch. `CLAUDECLOUD:CONFIG` therefore keeps `token_hash`
(SHA-256 of the token the credential was last written with; never the token). A
launch whose current `GH_TOKEN` hashes differently updates the vault credential
first (and stores the new hash); if that update fails the order is a startup
error and no session starts. Otherwise a session would push with the new token,
fail to open its pull request with the stale one, and leave an orphan branch.
`doctor` warns when `GH_TOKEN` differs from the stored hash.

`GH_TOKEN` needs to push and open pull requests (Contents and Pull requests:
read and write). It serves three purposes with one value: the `github_repository`
clone/push token, the GitHub MCP credential, and the REST lookup of the pull.

`doctor` changes nothing and spends nothing: key check (`models.list`), the
stored ids and that each still exists, whether the agent moved past the pinned
version, and the last account-level fault a launch saw
(`CLAUDECLOUD:LASTERROR`, for example "Anthropic credit balance is too low").

## Launch

`client.beta.sessions.create(...)` with `max_retries=0` (the SDK must not repeat
a create), and:

- `agent`: `{"type": "agent_with_overrides", "id", "version": <stored>, "model": <model>}`.
  The agent is pinned to the stored version. The model is the order's MODEL
  cable value (`anthropic:<id>`, the Model node's Anthropic provider), else the
  model `setup --model` stored in `CLAUDECLOUD:CONFIG`, else `claude-sonnet-5-5`.
  A bare Cursor id is refused with a non-retryable startup error; a blank (or the
  `auto` an order without a model carries) means "no preference".
- `environment_id` and `vault_ids` from the stored config.
- `resources`: one `github_repository` with the order's repo URL,
  `authorization_token` = `GH_TOKEN` (the git proxy injects it; it is never in
  the container and never in the prompt, trace, log or an error) and
  `checkout` = the base branch (`dev`, `agents`, `master`, `main`, first that
  exists), or for a fix the branch to fix.
- `budget`: from the `BUDGET_USD` parameter (dollars; blank = none), as
  `{"type": "limit", "max_list_cost": {"amount": "<cents>", "currency": "USD"}}`.
  A value that is not a positive number is a startup error, never "no cap".
- `metadata`: `order_id`, `issue`, `graph`, `branch`, `repo`, `kind`
  (`order` or `fix`), `fixes_pr` (max 8 keys). A restarted back-end reads
  `branch`, `repo` and `kind` from here.
- `initial_events`: one `user.message` with the work order, the branch and PR
  instructions, and pictures as `image` blocks (URL or base64). The work starts
  in the same call: a session with `initial_events` is created directly in
  `running`.

Branch: `samdesk/issue-<n>-<first 8 of the order id>` (`samdesk/order-...` with no
ticket). A **new order** creates that branch, pushes it, and opens exactly one
pull request into the base with `create_pull_request`, its description holding
`Closes #<n>`. Any `ref` on a new order is only its **base** (`develop` gets a
branch and a pull request into it; nothing is ever pushed to a trunk). A **fix**
is an order that names its pull (`fixes_pr`) or whose `ref` has an **open pull
request** (checked through GitHub REST; the runtime then sets `fixes_pr` on the
order so the loop treats it as a fix). It checks out the existing branch, pushes
to it only, and opens nothing. A fix whose branch is the repository's default
branch is refused. The branch head is recorded at launch (`base_sha` in the
session metadata): a fix that ends with the head unchanged is an `error`
("nothing was pushed"), and one that opened another pull request is an `error`
naming it.

The session id is announced to the loop (`on_agent`) the moment `create`
returns, which writes `CLAUDECLOUDRUN:<session_id>`. Before `create` the loop
sets `CLOUDLAUNCHING:<order_id>`. A mark with no run (a create that timed out
but was accepted, or a crash between `create` and the run hash) is never
answered with a second create. `ClaudeCloudManager` looks the session up by the
`order_id` in its metadata every 15 s for `LAUNCH_RECOVERY_SEC` (10 minutes,
Anthropic may list a session late), keeping the order on the persistent line
(so a restart does the same). A session found is adopted and followed like any
other; only after the window is the order filed `error` / `launch-unknown`.
`sessions.create` gets a 180 s timeout and no SDK retry; every other call is
bounded to 20 s and one retry, so a slow call cannot stall the manager loop.

## Following, finishing, cancelling

`poll` reads the session. A session has `status` (`rescheduling`, `running`,
`idle`, `terminated`) but **no stop reason**; that is on its newest
`session.status_idle` event, read with one `events.list(types=[...], order="desc",
limit=1)` and only once the session is idle.

| Session | Result |
|---------|--------|
| `running` / `rescheduling` | running (GitHub is not asked) |
| idle, `end_turn`, a PR on the branch (REST `GET /pulls?head=owner:branch&state=all`, an open one preferred) | **handoff** with that URL (`finished` is written by the loop after the stop below) |
| idle, `end_turn`, no PR | `error`: finished with no pull request |
| idle, `end_turn`, fix order | handoff onto the pull it was ordered against (no lookup when `fixes_pr` names it) |
| idle, `budget_reached` | `error`: budget reached |
| idle, `requires_action` | `error` with the reason, then `user.interrupt` (should not happen with `always_allow`) |
| idle, `retries_exhausted` / `refusal` | `error` |
| `terminated` | `error` with the last `session.error` message |
| 404 | `error` |
| any other API failure, or a failed GitHub read | the poll is skipped and retried (a failed lookup is never "no PR") |

**Cancel** (`user.interrupt`, abort, reject, relaunch-guard): the session is
retrieved first. If it is already `idle` or `terminated` **nothing is sent**.
Otherwise `user.interrupt` is sent and the session is read until it is idle (up
to 5 times, 1 s apart); a session that stays running raises so the order stays
and the loop retries. Once an order is settled the runtime sends nothing more:
the handoff's stop on an idle session sends no event, and the 30-minute watch
after a handoff only reads (and interrupts if a session ever starts running
again). An idle session costs nothing.

Following for the operator's trace is separate from deciding the outcome
(`events.py`): the documented reconnect pattern, open the SSE stream, list the
history, handle history then stream, dedupe by event id, reconnect on a drop. A
follower ends when its run is no longer open, when it has been quiet for 60 s
after an idle or terminated event, or on `close()`. A follower that dies costs
a gap in the trace, never an order. The id of the last event written is kept on
the run hash (`trace_cursor`), so a restart or a re-follow resumes after it
instead of writing the whole history again.

## Errors

- **Startup error** (the session never existed): not set up (no ids in
  `CLAUDECLOUD:CONFIG`), no `GH_TOKEN`, a model from another provider, a bad
  `BUDGET_USD`, 401/403 (auth), any other 4xx on create (an unreachable repo,
  bad request), and "credit balance is too low" (400). Not retried. Auth and
  credit faults are also written to `CLAUDECLOUD:LASTERROR` for `doctor`.
- **Retryable startup error**: only 429 and 529, which Anthropic returns before
  doing any work. Honors `retry-after`; the loop bounds attempts
  (`MAX_LAUNCH_ATTEMPTS` = 3) and keeps the order's place on the persistent
  `CLOUDQUEUE`, so a restart keeps the backoff.
- **Unconfirmed create** (timeout, connection error, 5xx): the session may exist
  and may open a PR. Never repeated. The runtime looks the session up by the
  `order_id` it put in the metadata (`sessions.list(agent_id=...,
  created_at_gte=...)`) and adopts it; if none is listed yet, or the lookup
  itself fails, it raises `LaunchOutcomeUnknown` (deliberately not an
  `AgentError`) so the loop keeps `CLOUDLAUNCHING`, and the manager repeats the
  lookup on later passes (see Launch) before it files the order as failed.
- **Run error**: anything after the session exists. `error`, never retried.

## Traces

Same `AGENTTRACE` / `AGENTLOG` sinks and file layout as the Cursor factories
(`samdesk_contracts.trace`), keyed by session id: `run` (prompt, branch, model),
`assistant` (`agent.message`), `thinking` (a marker only; `agent.thinking`
carries no text), `tool_call` (`agent.tool_use` / `agent.mcp_tool_use` and their
results), `usage` (`span.model_request_end.model_usage`), `cost`
(`session.usage`: cumulative tokens and `list_cost`), `status`, `error`,
`reattach`, `stream_error`.

## Requirements

- `ANTHROPIC_API_KEY` (Console org with credit) and `GH_TOKEN` (`secrets.yaml`).
  Both reach the container as platform secrets (#553); the BE sees only these two.
- `python -m ClaudeCloudManager setup` run once.
- The repository on GitHub; the token able to push to it and open PRs.
- Parameters (`parameters.yaml`): `BUDGET_USD`, `MAX_DEPTH`.

## Why the pull request goes through the GitHub MCP server

The Managed Agents docs are explicit: a `github_repository` resource gives the
container a clone and `git push` through Anthropic's git proxy (the token never
enters the sandbox), but "to generate pull requests you also need GitHub MCP
server access ... create PR via the MCP `create_pull_request` tool
(authenticated via the vault)". Nothing in the docs or the SDK shows the proxy
creating pull requests, so setup builds the MCP path: a `url` MCP server on the
agent, a vault with a `static_bearer` credential for that URL, and `vault_ids`
on the session. If the live smoke shows the proxy can open PRs, drop the vault
and the allowlist and tell the agent to use the REST API through git.

## Verified against `anthropic==2.22.0`

Checked by installing the pinned SDK in a throwaway venv and reading signatures
and models (no API call was made). Nothing below is a guess.

- `client.beta` has `agents` (`archive create list retrieve update versions`),
  `environments` (`archive create delete list retrieve update work`), `sessions`
  (`archive create delete events list resources retrieve threads update`) and
  `vaults` (`archive create credentials delete list retrieve update`). The SDK
  adds the `managed-agents-2026-04-01` beta header itself; every call takes an
  optional `workspace_id`.
- `agents.create(*, model, name, description, execution_identity, mcp_servers,
  metadata, multiagent, skills, system, tools)`; `agents.update(agent_id, *,
  version, ...same fields...)` (omitted fields are kept, arrays are replaced);
  `agents.retrieve(agent_id, *, version)`; `agents.list(*, include_archived,
  limit, page, created_at_gte, created_at_lte)` returns a cursor page. The agent
  has `id`, `version`, `archived_at`.
- Tool shapes: `{"type": "agent_toolset_20260401", "default_config":
  {"enabled", "permission_policy"}, "configs": [{"name", "enabled",
  "permission_policy"}]}`, `{"type": "mcp_toolset", "mcp_server_name",
  "default_config", "configs": [{"name", "enabled", "permission_policy"}]}`;
  policies are `always_allow`, `always_ask`, `auto`. MCP servers:
  `{"type": "url", "name", "url"}`.
- `environments.create(*, name, config, description, metadata, scope)`;
  `config = {"type": "cloud", "networking": {"type": "limited",
  "allow_mcp_servers", "allow_package_managers", "allowed_hosts"}, "packages"}`
  (or `{"type": "unrestricted"}`); `environments.update(environment_id, *, config,
  ...)`; `retrieve`, `list(limit, page, include_archived)`. `archived_at` exists.
- `sessions.create(*, agent, environment_id, async_tools, budget,
  initial_events, metadata, resources, title, vault_ids)`. `agent` is a string,
  `{"type": "agent", "id", "version"}` or `{"type": "agent_with_overrides", "id",
  "version", "model", "system", "tools", "mcp_servers", "skills"}`. `budget` is
  `{"type": "limit", "max_list_cost": {"amount": "<cents as text>", "currency":
  "USD"}}`. `initial_events` takes `user.message` (`content`: `text`, `image`,
  `document` blocks; an image `source` is `{"type": "url", "url"}` or `{"type":
  "base64", "media_type", "data"}`) or `user.define_outcome`. A `github_repository`
  resource is `{"type", "url", "authorization_token", "checkout": {"type":
  "branch", "name"} | {"type": "commit", "sha"}, "mount_path"}`.
- `sessions.retrieve(session_id)` returns `id`, `status` (`rescheduling`,
  `running`, `idle`, `terminated`), `metadata`, `usage`, `budget`, `agent`,
  `vault_ids`. **It has no `stop_reason`.** `sessions.list(*, agent_id,
  agent_version, created_at_gt/gte/lt/lte, order, limit, statuses, page,
  include_archived)`: no metadata filter.
- `sessions.events.send(session_id, *, events)`, `.list(session_id, *, types,
  order, limit, page, created_at_*)`, `.stream(session_id, *, event_deltas,
  timeout)` returns a `Stream` usable as a context manager. Event `type`s used:
  `user.interrupt`, `agent.message`, `agent.thinking`, `agent.tool_use`,
  `agent.tool_result`, `agent.mcp_tool_use`, `agent.mcp_tool_result`,
  `span.model_request_end` (`model_usage`: `input_tokens`, `output_tokens`,
  `cache_read_input_tokens`, `cache_creation_input_tokens`), `session.usage`
  (`usage.list_cost`, `budget`), `session.error`, `session.status_idle` /
  `_running` / `_rescheduled` / `_terminated`. `session.status_idle.stop_reason.type`
  is one of `end_turn`, `requires_action`, `retries_exhausted`, `budget_reached`,
  `refusal` (with `stop_details`).
- `vaults.create(*, display_name, metadata)`; `vaults.credentials.create(vault_id,
  *, auth, display_name, metadata)` with `auth` `{"type": "static_bearer",
  "mcp_server_url", "token"}` (or `mcp_oauth`, `environment_variable`);
  `vaults.credentials.update(credential_id, *, vault_id, auth, ...)` with
  `{"type": "static_bearer", "token"}`; `credentials.list(vault_id, ...)`.
- `client.models.list(*, limit, ...)`. The client defaults to `max_retries=2`
  and a 600 s timeout; `client.with_options(max_retries=0)` disables the repeat.
- Error classes `AuthenticationError`, `PermissionDeniedError`, `NotFoundError`,
  `ConflictError`, `RateLimitError`, `BadRequestError`, `InternalServerError`,
  `APITimeoutError`, `APIConnectionError` (all `APIStatusError` carry
  `status_code`, `message`, `response`).

From the docs (local copy of the Claude API skill, `managed-agents-*.md`):
`initial_events` starts the work in the same call and creates the session
directly in `running`; `user.interrupt` jumps the queue, ends the turn with
`stop_reason: end_turn` and is a no-op against an idle session; at
`budget_reached` an interrupt is accepted and ignored; the stream has no replay
so every reconnect overlaps it with a history fetch; a `github_repository`
token is injected by the git proxy and is never in the container; an invalid
vault credential does not block session creation (it surfaces as a
`session.error`).

## Not verified (needs the live smoke, W4)

No API call could be made while building this, so these are read from the docs
or are my reading of them, not observed:

- The GitHub MCP tool names in the allowlist (`create_pull_request`,
  `list_pull_requests`). Only `create_pull_request` is named in the docs. Edit `GITHUB_MCP_TOOLS` in
  `config.py` and re-run setup if the server names differ.
- That `https://api.githubcopilot.com/mcp/` accepts a personal access token as a
  `static_bearer` credential (the docs show an OAuth credential for it).
- That `limited` networking with `github.com` and `api.github.com` is enough for
  clone, push and the MCP call (the docs say the git proxy and MCP proxy run
  Anthropic-side).
- The exact wording of the "credit balance is too low" error and which status
  carries it; the runtime matches the phrase in any error message at any status.
- That an agent that has opened its PR stops by itself (the prompt says so).
  If it does not, the loop's handoff stop (`user.interrupt`) ends the turn.
- The model ids accepted by `agent_with_overrides.model` beyond the strings in
  the Model node's catalog.

## Tests

`tests/test_claude_cloud_runtime.py` (launch, finish with and without a PR, a
fix, budget, `requires_action`, cancel, reattach, startup vs run errors, trace
mapping, reconnect), `tests/test_claude_cloud_setup.py` (setup idempotence,
in-place update, adoption by name, policy, doctor) and
`tests/test_claude_cloud_fake_fidelity.py` (every call the back-end makes is
checked against the real SDK method signatures), and
`tests/test_claude_cloud_flow.py` (the real loop over the fake: registry,
settlement, nothing sent after settle, restart, persistent queue, no blind
relaunch), `tests/test_claude_cloud_node.py` (the model and the board over that
loop: an order in, a PR out, the board settles; budget reached shows failed with
its reason; abort, remove, dismiss; the MODEL pin; the budget) and
`tests/test_claude_cloud_view.py` (`canvas`: the node on the canvas, its pins and
flow). The fakes are `tests/claude_cloud_fakes.py` (a Managed Agents client
that raises the SDK's own exceptions, and a GitHub). No test touches the network.
