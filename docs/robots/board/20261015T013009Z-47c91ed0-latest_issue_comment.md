# latest_issue_comment

- module: samdesk_contracts.human_gate
- signature: removed (was latest_issue_comment(owner, repo, number, *, api=None) -> (ok, body, error))
- when: Never. WorkDispatcher took a failure reason from the newest issue comment; it now comes from the `CLOUDFINISHED` status.
- replaces: latest_issue_comment
