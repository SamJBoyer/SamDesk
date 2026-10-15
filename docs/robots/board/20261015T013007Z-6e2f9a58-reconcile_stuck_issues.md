# reconcile_stuck_issues

- module: samdesk_contracts.human_gate
- signature: removed (was reconcile_stuck_issues(owner, repo, close_completed, *, api=None) -> (closed, failed))
- when: Never. It existed only for `scripts/backfill_issue_lifecycle.py`, which is also removed.
- replaces: reconcile_stuck_issues
