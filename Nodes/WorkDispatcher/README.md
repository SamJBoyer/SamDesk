# WorkDispatcher

A person approves which labeled GitHub issue CloudFactory should do.

The repo URL comes from a GIT sink cabled to a Git node. The target-label
dropdown is filled from labels on that repo and saved as `ISSUE_LABEL`. A
POLL sink (`poll_remote`) fetches the remote when a POLL or WILDCARD cable
fires. There is no timer. Changing the target label does not fetch; the
next poll does. Clicking a ticket publishes a CLOUDORDER (no
`ref`; CloudFactory starts at the default branch) and moves the issue from
the target label to `in-progress`. An issue that loses the label leaves the
board on the next poll.

GitHub reads live in `megadesk_contracts.human_gate`.
