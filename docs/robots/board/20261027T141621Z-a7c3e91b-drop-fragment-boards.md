# drop fragment boards

Task note, not a function card. Do not merge it into `ROBOTS.md`.

**Issue.** Three inbox cards were removal stubs: a signature, `when: Never`, and `replaces` set to the same name. They did not say what the call did, what failed, or what replaced it. A later agent opening one of them cold had a fragment and no context.

**Change.** Deleted:

- `20261015T013006Z-d58b1c04-relabel_issue.md` — "It had no caller outside tests."
- `20261015T013007Z-6e2f9a58-reconcile_stuck_issues.md` — named `scripts/backfill_issue_lifecycle.py` and stopped there.
- `20261015T013010Z-e81a4c6f-list_open_pr_texts.md` — "Only the stale-issue sweep used it."

The removal itself is already on `20261015T013000Z-5b1e7a42-label-lifecycle-removal.md` (`**Removed.**` lists `relabel_issue`, `reconcile_stuck_issues`, `list_open_pr_texts`, and the backfill script).

**Left in place.** Cards that state a caller-visible rule stayed, including the other `when: Never` cards: `issue_status` (run state is Redis, not GitHub labels), `latest_issue_comment` (failure text comes from `CLOUDFINISHED`), and `sweep_stale_issues` (`poll_once` is `poll_orders()` plus `poll_runs()`). Function cards with a `when` and a real `replaces` stayed. Task notes with an issue and a change stayed.

**Behavior to know.** `20261022T161435Z-c4e81b20-junk-sweep.md` still cites `20261015T013007Z-6e2f9a58-reconcile_stuck_issues`. That file is gone. The sentence around the citation is still right: the backfill script and `human_gate.reconcile_stuck_issues` were already gone. Use the label-lifecycle card for the list.
