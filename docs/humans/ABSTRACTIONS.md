# ABSTRACTIONS

The abstractions implemented in this repo. Keep this file accurate so it remains a reliable orientation while the repo changes.

## Tickets and runs

A **ticket** is a GitHub issue a person wants an agent to do. A **run** is a cloud agent working on one. They live in two different places, and the repo keeps them apart on purpose.

### The `agent-ready` label is intake, and a person owns it

A person applies the label to say "do this." WorkDispatcher lists issues carrying it (the label is configurable, `agent-ready` is the default). Nothing in this repo writes labels. Code does not move a ticket through `dispatched`, `in-progress`, `in-review`, or `agent-failed`; those labels were removed because they copied run state onto GitHub, where it drifted from the truth and failed without an error.

### Where a run stands lives in Redis

The factories keep the record, and it is the only record:

- `WORK:<order_id>`: the order WorkDispatcher published. Carries `issue` and `repo_url`.
- `CLOUDRUN:<agent_id>` (CloudFactory) and `REMOTERUN:<agent_id>` (CloudRemote): a launched run, with `status` and, once it opens one, `pr_url`.
- `CLOUDFINISHED`: a stream with one entry per order that ended in `startup_error`, `error`, or `cancelled`. Success is never written here; success is the pull request.
- `CLOUDQUEUE:<sink_id>`: orders CloudRemote is holding for a free machine.

### A claim is derived, never stored

WorkDispatcher decides whether a ticket is taken by reading that registry (`_issue_claims`). A ticket is **claimed** while it has a live run, a run that has handed off a pull request, a held remote order, or an order the dispatcher itself just sent. A ticket whose newest order **failed** is offered again with a red lamp. A ticket whose newest order was cancelled, or that has no order, is simply offered. There is no state to reset and no sweep, because nothing is written that could go stale.

If Redis cannot be read the board shows an error and lists nothing, rather than guess.

### GitHub is told one thing: `Closes #N`

When a run hands off a pull request, CloudFactory appends `Closes #<issue>` to the pull request body (`link_pr_to_issue`). That is the whole write. `dev` is not the default branch, so GitHub ignores the keyword on its own; `.github/workflows/issue-lifecycle.yml` runs when a pull request into `dev` closes and, if it merged, closes each linked issue as completed with a `Closed in <sha>` comment. A pull request closed without merging changes nothing. The workflow fails (red run) if a linked issue cannot be closed.

Known edge: a ticket whose pull request is closed without merging stays hidden from the board, because its run still holds it. There is no GitHub signal for that case any more.
