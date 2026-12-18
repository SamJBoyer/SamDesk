# 556: review fixes for the ClaudeCloud back-end (PR #567)

Follows `20261217T140000Z-556-claudecloud-backend.md`; that card's "PR creation", "fix rule" and "allowlist" lines are superseded by this one.

- **Unconfirmed create.** `sessions.create` has a 180 s timeout and no SDK retry. A launch mark with no run (a timed-out create that was accepted, or a crash between create and the run hash) is now looked up by the metadata `order_id` every 15 s for 10 minutes (`ClaudeCloudManager._launch_outcome_unknown`; the order stays on the persistent `CLOUDQUEUE`, so a restart continues). Found: adopted and followed. Only after the window: `error` / `launch-unknown`. Never created twice.
- **Stale vault credential.** `CLAUDECLOUD:CONFIG.token_hash` (SHA-256 of `GH_TOKEN`, never the token). A launch whose token hashes differently refreshes the vault credential first (failure = startup error, no session); `doctor` warns on a mismatch.
- **`setup --model`** is the fallback model: order MODEL, else `config["model"]`, else `claude-sonnet-5-5`.
- **Fix rule.** A fix is an order with `fixes_pr`, or whose `ref` has an open PR (REST). Any other `ref` is only a base: branch from it, PR into it. A fix on the default branch is refused. The runtime sets `fixes_pr` on the order so the shared loop treats it as a fix; the manager's `_fixes_existing_branch` is overridden to that rule (a bare `ref` no longer routes a new order through the fix path). A fix records the branch head at launch and errors if it ends unchanged or opened another PR.
- **Allowlist** is `create_pull_request`, `list_pull_requests`.
- **Bounded calls.** Default client: `max_retries=1`, 20 s. Cancel confirms up to 3 times, 1 s apart.
- **Trace cursor.** `trace_cursor` on the run hash; the follower resumes after it.
- **Tests.** Late-appearing session, crash before the run hash, window expiry, rotation, trunk `ref`, ref with open PR, default-branch refusal, model precedence, fix nothing-pushed / second PR, cursor resume, and `test_claude_cloud_fake_fidelity.py`, which checks every fake call against the real SDK method signatures.
