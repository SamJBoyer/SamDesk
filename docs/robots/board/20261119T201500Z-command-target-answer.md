# Command TARGET issue answer (#429)

Issue [#429](https://github.com/SamJBoyer/SamDesk/issues/429) is a `target`-label smoke ticket (`Hello how are you?`). The matching `command` work order says to **modify the git issue** with an answer, not to add a repo file (`issues/429.txt` was rejected on PRs #451 and #452).

Cloud agent installation tokens can open pulls but cannot `PATCH` issues. `samdesk_contracts.human_gate.update_issue_body` is the shared write helper (same pattern as `close_completed_issue`). `tools/scripts/command_target_answer.py` runs from `.github/workflows/command-target.yml` on `pull_request` to `dev` when the head commit subject is `Command` and the message names `#N`. It appends an `**Answer:**` block; a greeting like “how are you” gets a short polite reply.

For #429, merge the Command pull so the workflow updates issue #429 on GitHub.