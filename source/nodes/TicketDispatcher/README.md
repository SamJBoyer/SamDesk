# Ticket Dispatcher

A person approves which labeled GitHub issue CursorCloudFactory should do.

The repo URL comes from a REPO sink cabled to GH Access Node. The target-label
dropdown is filled from labels on that repo and saved as `ISSUE_LABEL`. A
WHEN sink (`poll_remote`) fetches the remote when a WHEN cable
fires. There is no timer. Changing the target label does not fetch; the
next poll does. Changing the repo cable clears the board. A poll result is
applied only for the URL it was fetched for, so a listing still in flight
for the previous repo cannot repaint the new one. Clicking a ticket publishes a WORK
hash on the work_order cable (the repo and the request together; no model, no `ref`; the work stage adds the model and CursorCloudFactory starts at `dev`).

Nothing writes to the issue. The label is the only thing GitHub holds,
and a person applies it. Which tickets are taken comes from Redis, the
registry the factories already keep: a ticket is hidden while it has a live
`CLOUDRUN` or `REMOTERUN`, a run that handed its pull request to GitHub, an
order held in a `CLOUDQUEUE`, or an order this node sent since it started.
That last claim lasts 15 minutes (`SESSION_CLAIM_TTL_SEC`): if no run, queue
entry, or settled row has appeared by then, the order is taken to have been
lost and the ticket comes back.
A ticket whose newest order ended in `startup_error` or `error` stays on
the board with a red lamp and the reason (`could not start` or `run failed`)
on the tooltip; the same click dispatches it again. A cancelled or rejected
order returns the ticket unmarked. If Redis cannot be read the poll reports
that on the status line and lists nothing, because a guess could start a
second agent on a taken ticket. An issue that loses the watched label
leaves the board on the next poll.

A ticket whose pull request is closed without merging stays hidden: the run
holds it until its hash is gone. Merging closes the issue through
`.github/workflows/issue-lifecycle.yml`.

`MAX_DEPTH` is the same setting Merge Resolver uses (default 2, limit 20).
The ticket well reserves that many rows, so the node keeps its height as
issues arrive and leave, then scrolls. A poll that returns more issues than
the cap still seats every issue; nothing is dropped, blocked, or rejected.
The depth field on the label row is what Capture writes back.

If nothing is listening on a cabled sink (the work stage or factory is not
running), the dispatch is refused with `WorkUndelivered`: the status line says
*Not delivered*, the ticket stays, and nothing is claimed. When only some sinks
were reached, those orders are claimed and the ticket leaves. An unexpected error in a poll
shows as `Poll failed: …` on the status line and in the canvas log; the next
poll still runs.

GitHub reads live in `samdesk_contracts.human_gate`.
