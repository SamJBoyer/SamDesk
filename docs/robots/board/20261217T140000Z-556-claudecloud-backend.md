# 556: ClaudeCloudFactory back-end, Managed Agents on API tokens (#548 wave 2)

## Change

- `source/nodes/ClaudeCloudFactory/ClaudeCloudManager/` (back-end only; the node is wave 3):
  - `manager.py`: `ClaudeCloudManager(CloudFactoryManager)`, reuse through the `runtime=` seam as `CloudRemoteManager` does. Registry `CLAUDECLOUDRUN:<session_id>`; persistent `CLOUDQUEUE`/`CLOUDQUEUEMETA`, `CLOUDLAUNCHING`, settled-row claims, handoff-then-stop and the post-handoff watch all come from the shared loop.
  - `runtime.py`: `ClaudeCloudFactory` (launch, poll, cancel).
  - `setup.py`: `python -m ClaudeCloudManager setup` (idempotent) and `doctor`.
  - `events.py`: trace follower (stream, then history, dedupe by id, reconnect).
  - `config.py`, `__main__.py` (`run`, `setup`, `doctor`, `runs`), `README.md`, `secrets.yaml`, `parameters.yaml` (`BUDGET_USD`, `MAX_DEPTH`).
- `samdesk_contracts/wire/claude_cloud.py` (+ `wire/__init__.py`, `claims.py` scanning `CLAUDECLOUDRUN:*`), documented in `source/contracts/redis/README.md` and `runner.md`.
- Tests: `tests/test_claude_cloud_{runtime,setup,flow}.py` with `tests/claude_cloud_fakes.py` (fake Managed Agents client raising the SDK's real exceptions, fake GitHub). `tests/conftest.py` gets the node on `sys.path`.

## Decisions

- **Finished = session idle with `end_turn` AND a PR on the branch (GitHub REST).** The session object has no stop reason (checked in `anthropic==2.22.0`); it is on the newest `session.status_idle` event, read only once the session is idle. The runtime returns a handoff (`result` = PR URL, `provider_finished`); the loop writes `finished` after its stop. Nothing is asked of GitHub while the agent is still running.
- **Cancel** = `user.interrupt`, then read the session until idle. A session already idle or terminated gets **no event**, so a settled order never receives another one (the handoff stop and the 30-minute watch only read).
- **Never a second PR.** `sessions.create` runs with `max_retries=0`. A create that may have started (timeout, connection reset, 5xx) is looked up by the `order_id` in the session metadata and adopted; if that fails the runtime raises `LaunchOutcomeUnknown` (not an `AgentError`), the loop keeps `CLOUDLAUNCHING`, and the order is filed `error` / `launch-unknown`, never relaunched. Only 429/529 are retryable; 401/403, other 4xx and "credit balance is too low" are non-retryable startup errors (auth and credit are also written to `CLAUDECLOUD:LASTERROR` for `doctor`).
- **PR creation goes through the GitHub MCP server plus a vault `static_bearer` credential.** The docs say a `github_repository` resource gives clone and `git push` through the git proxy only, and that PRs need the MCP `create_pull_request` tool. Nothing in the docs or SDK shows the proxy creating PRs. The agent's `mcp_toolset` is an allowlist (`create_pull_request`, `list_pull_requests`, `get_pull_request`, `update_pull_request`), all `always_allow`, so the agent cannot merge or delete.
- **No session ever waits for confirmation.** `always_allow` on the agent toolset and on every enabled MCP tool (an `mcp_toolset` defaults to `always_ask`). `requires_action` is still handled: error, then interrupt.
- **Setup never re-creates and never archives/deletes.** Ids from `CLAUDECLOUD:CONFIG`, else by name, else `create`; agent updated in place with its current version (a no-op keeps the version; one 409 retry). Launch never calls `agents.*`; it pins the stored `agent_version` with `agent_with_overrides` carrying the MODEL cable's model (`anthropic:<id>`; blank or `auto` runs the default `claude-sonnet-5-5`; a Cursor id is a startup error).
- **No `pyproject.toml` yet.** `tests/test_discovery.py` requires every folder with one to declare a `SamDesk.nodes` entry, and discovery only puts node directories with a manifest on the import path. Wave 3 adds both. Until then run `PYTHONPATH=source/nodes/ClaudeCloudFactory python -m ClaudeCloudManager ...`.

## Verified vs not

Every SDK call and field was read from the pinned SDK in a venv outside the repo (full list in the node README). No API call was made. **Not verified, for the live smoke (W4):** the GitHub MCP tool names other than `create_pull_request`; that `api.githubcopilot.com/mcp/` accepts a PAT as `static_bearer`; that `limited` networking with `github.com`/`api.github.com` suffices; the exact credit-error status; that an agent stops by itself after opening its PR (the loop's interrupt covers it).

## Tests

Headless, fake client, fake GitHub, throwaway Redis (not 6379). `test_claude_cloud_runtime.py` 44, `test_claude_cloud_setup.py` 18, `test_claude_cloud_flow.py` 22. Covered: launch, finish with PR, finish without PR, fix order, `budget_reached`, `requires_action`, terminated, cancel (and no event to an idle session), restart reattach, persistent queue across a restart, startup vs run errors, blind relaunch (adopt / unknown / lookup failure), setup idempotence, lost-config adoption, policy, doctor, trace mapping, reconnect and dedupe.

## Follow-ups

- Wave 3 node: model/view on `runner.factory.FactoryModel` reading `CLAUDECLOUDRUN:*`, entry point, `pyproject.toml`, API.md, flow test.
- The factory board (`runner/factory.py`) and `FakeCloudFactory` in the canvas harness do not know `CLAUDECLOUDRUN` yet.
- `#555` may also touch `wire/claims.py` (a second run prefix); merge by keeping both.
