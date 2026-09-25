# AutoIntegrate

A person sends CloudFactory at an open pull request GitHub marks
`mergeable: false`.

The repo URL comes from a GIT sink. A POLL sink (`poll_remote`) fetches
conflicting pull requests when a POLL or WILDCARD cable fires. There is no
timer. A connection lamp and a depth field size the list. Clicking a ticket
publishes a CLOUDORDER whose `ref` is that pull request's branch, and stales
the PR so the next poll cannot send a second agent. The stale mark drops if
the PR leaves the fail list.

`list_merge_prs` in `megadesk_contracts.human_gate` reads GitHub's
`mergeable` field. `false` is this queue; `true` is PRManager's. A pull
GitHub has not scored yet stays off both.
