# WorkDispatcher

A person approves which labeled GitHub issue CloudFactory should do.

The repo URL comes from a GIT sink cabled to a Git node. The target-label
dropdown is filled from labels on that repo and saved as `ISSUE_LABEL`. A
POLL sink (`poll_remote`) fetches the remote when a POLL or WILDCARD cable
fires. There is no timer. Changing the target label does not fetch; the
next poll does. Clicking a ticket publishes a WORK hash (no
`ref`; CloudFactory starts at the default branch). The factory moves the
issue label; the click does not. Failed (`agent-failed`) tickets stay on
the board with a magenta lamp and the failure reason on the tooltip; the
same click dispatches them again. An issue that loses the watched label
leaves the board on the next poll.

GitHub reads live in `megadesk_contracts.human_gate`.
