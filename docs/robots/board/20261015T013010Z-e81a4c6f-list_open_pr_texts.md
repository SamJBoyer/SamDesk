# list_open_pr_texts

- module: samdesk_contracts.human_gate
- signature: removed (was list_open_pr_texts(owner, repo, *, api=None, limit=ISSUE_LIST_LIMIT) -> (ok, [(number, text)], error))
- when: Never. Only the stale-issue sweep used it.
- replaces: list_open_pr_texts
