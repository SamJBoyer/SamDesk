# apply_pull_lifecycle

- module: samdesk_contracts.human_gate
- signature: apply_pull_lifecycle(owner, repo, body, *, merged, commit="", api=None) -> int
- when: When a pull into `dev` closes, close each issue its body names with `Closes`/`Fixes`/`Resolves #N` if it merged; an unmerged pull changes nothing. Returns how many issues closed.
- replaces: apply_pull_lifecycle that moved issues of an unmerged pull to the `agent-failed` label with a comment
