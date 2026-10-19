# label-lifecycle-removal

Task note, not a function card.

**Issue.** Run progress was written onto GitHub issues as labels (`dispatched`, `in-progress`, `in-review`, `agent-failed`) by the factory, a once-a-minute sweep, a merge workflow, and a one-off backfill script. It never worked reliably and never produced an error: every write was best-effort, `_write_status` return values were ignored, `_ticket()` returned `None` silently on four conditions, the sweep guessed "failed" from a registry it only partly saw (it marked live CloudRemote runs failed), and the label writes were not atomic. Run state already lives in Redis (`WORK`, `CLOUDRUN`, `REMOTERUN`, `CLOUDFINISHED`, `CLOUDQUEUE`), so the labels were a drifting copy.

**Change.** Nothing writes labels now. `agent-ready` is intake only and a person owns it. WorkDispatcher derives "taken" and "failed" from Redis (`_issue_claims`). The only GitHub writes left are `Closes #N` on the handed-off pull request (`link_pr_to_issue`) and closing the issue when a pull into `dev` merges (`close_completed_issue`, run by `.github/workflows/issue-lifecycle.yml`).

**Removed.** `issue_status`, `relabel_issue`, `reconcile_stuck_issues`, `latest_issue_comment`, `list_open_pr_texts`, `LABEL_DISPATCHED`, `LABEL_IN_PROGRESS`, `LABEL_IN_REVIEW`, `LABEL_AGENT_FAILED`, `LIFECYCLE_LABELS`, `CloudFactoryManager.sweep_stale_issues` and its helpers, `_claim_ticket`, `_write_status`, `scripts/backfill_issue_lifecycle.py`. The `Closes #N` line the factory used to append to the agent prompt is gone; the pull request body patch is the one mechanism.

**Behavior to know.**
- If Redis cannot be read, WorkDispatcher reports it on the status line and lists nothing.
- A ticket whose pull request is closed without merging stays hidden (its run still holds it). No GitHub signal covers that case now.
- `scripts/issue_lifecycle.py` exits non-zero when a linked issue cannot be closed.
- `CloudFactoryManager._ticket` logs a warning when a ticket exists but cannot be linked (no token, or the lookup failed).
- Tests that poll a WorkDispatcher now need the `redis_client` fixture.
- `docs/robots/ROBOTS.md` still describes the label lifecycle (the WorkDispatcher entry, and the `agent-ready` → `dispatched` → `in-progress` → `in-review` paragraph with the sweep and backfill script). A synthesis issue should fold these cards in and retire those lines.
- Failures that predate this change, seen on a clean `HEAD`: the stale model and PRManager tests in `docs/bugs/stale_model_and_pr_manager_tests.md`; `test_layout_kit.py` (reads `Docs/STYLE.md`, now at `docs/humans/`); and several `test_cloud_traces`, `test_cloudfactory_flow`, `test_pr_manager_scope`, `test_redis`, and `test_trace_redis` tests, `test_delete_key_removes_the_member_from_the_model`, and `test_a_lost_redis_link_marks_the_column_labels`. Verified only with an in-process fake Redis, not a real server.
