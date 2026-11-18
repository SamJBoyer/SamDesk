# Claude Cloud Factory — what a node needs

## Issue

A Claude cloud factory would be a new FACTORY_NODE (WHERE = an Anthropic-hosted sandbox). CursorCloudFactory cannot be subclassed for it.

## Change

None. This card records the requirements discussed 2026-11-16.

## Notes

Vendor surface is Claude Managed Agents (beta `managed-agents-2026-04-01`): a pre-created agent id and environment id, then `POST /v1/sessions` with a `github_repository` resource and `initial_events`. There is no `auto_create_pr` and no `bc-` run id. The pull URL has to be read from session events or from GitHub after the session goes idle.

Keep the shared factory contract: WHERE sink, `AgentFactory` (launch / poll / cancel), `RUN_STATUSES`, `CLOUDSETTLED` / `CLOUDFINISHED`, traces. Give Claude its own Redis run prefix and teach `wire.claims` to scan it (`CLOUDRUN` / `REMOTERUN` only today).

Secrets: `ANTHROPIC_API_KEY` (platform + canvas compose + 1Password) and the existing `GH_TOKEN` as the session `authorization_token` (not logged). Graph parameters: `MAX_DEPTH`, agent id, environment id. The WORK `model` string is Cursor-shaped; the Claude model lives on the Agent resource, not the session.

Package: `source/nodes/ClaudeCloudFactory` (FE + BE), costume in `chrome.py`, `anthropic` on `source/requirements.txt`, a fake in the canvas harness, layout previews. Prompt and handoff differ for `fixes_pr` (push the existing branch, do not open a second pull).
