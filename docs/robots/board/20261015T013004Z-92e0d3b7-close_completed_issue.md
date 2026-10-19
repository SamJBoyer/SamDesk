# close_completed_issue

- module: samdesk_contracts.human_gate
- signature: close_completed_issue(owner, repo, number, *, commit="", api=None) -> (ok, error)
- when: Close one issue as completed, noting the merge commit in a `Closed in <sha>` comment.
- replaces: close_completed_issue that also deleted the `dispatched`, `in-progress`, and `in-review` labels
