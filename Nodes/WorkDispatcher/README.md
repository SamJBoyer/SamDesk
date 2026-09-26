# WorkDispatcher

A person approves which labeled GitHub issue CloudFactory should do.

The repo URL comes from a GIT sink cabled to a Git node. The target-label
dropdown is filled from labels on that repo and saved as `ISSUE_LABEL`. A
POLL sink (`poll_remote`) fetches the remote when a POLL or WILDCARD cable
fires. There is no timer. Changing the target label does not fetch; the
next poll does. Clicking a ticket publishes a WORK hash (no
`ref`; CloudFactory starts at `dev`). The factory moves the
issue label; the click does not. A poll lists only issues that carry
the target label. When that label is `agent-failed`, the row keeps a
magenta lamp and the failure reason on the tooltip; the same click
dispatches it again. An issue that loses the watched label leaves the
board on the next poll.

`MAX_DEPTH` is the same setting Merge Manager uses (default 2, limit 20).
The ticket well grows with the labeled issues up to that many rows, then
scrolls. A poll that returns more issues than the cap still seats every
issue; nothing is dropped, blocked, or rejected. The depth field on the
label row is what Capture writes back.

GitHub reads live in `megadesk_contracts.human_gate`.
