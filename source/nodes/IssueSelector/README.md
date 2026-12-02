# Issue Selector

A person approves which labeled GitHub issue leaves this board, and the output ring says what that press means.

The repo URL comes from a REPO input cabled to GH Access Node. A TARGET input reads a branch name from that node's branch dropdown. The target-label dropdown is filled from labels on the repo and saved as `ISSUE_LABEL`. A WHEN input (`poll_remote`) fetches the remote when a WHEN cable fires. There is no timer. Changing the target label does not fetch; the next poll does. Changing the repo cable clears the board. A poll result is applied only for the URL it was fetched for, so a listing still in flight for the previous repo cannot repaint the new one.

The ring replaces the single work-order output. It has three positions, clockwise from the top: **WORK_ORDER**, **COMMAND**, **TARGET**. Clicking the ring steps one position and cuts every cable on those pins. The live name is the `MUX` graph parameter (`work_order`, `command`, or `target`).

A row press follows the live position:

1. **WORK_ORDER**, with REPO connected. The issue is the command. The work hash's `ref` is the TARGET cable's branch when that cable names one. A missing TARGET leaves the ref empty; the factory chooses the base branch. A blank TARGET is the same. The instructions are the issue body, or the title when the body is empty.
2. **COMMAND**, with REPO connected. The issue title and body are broadcast on the COMMAND output, for an externally defined TARGET. The ticket stays, and nothing is claimed.
3. **TARGET**, with REPO connected. The issue is broadcast as `#<number>` on the TARGET output, for an externally defined COMMAND. The ticket stays, and nothing is claimed.

A press that sends then fires the WHEN output once, after that output has left, the way Pulse's tap fires WHEN. A press with no REPO cable does not fire it. A dispatch that does not land does not fire it either. `SEND_TICKETS` is that same press.

Hovering the ring names the mode and what is missing (`TARGET mode · needs REPO`, `WORK_ORDER mode · factory picks the branch`, `WORK_ORDER mode · feature`). A press with no REPO cable does nothing. In WORK_ORDER mode a missing work-order input says `no WORK_ORDER input` on the connection lamp.

The connection lamp is the remote, not the mode and not the lamp on a ticket. It is green when a poll lands, pulsing blue while that poll is in flight, and red when the poll fails or there is no repo yet. The hover starts with `green: connected · blue: connecting · red: error`. A poll or a dispatch follows that legend.

Nothing writes to the issue. The label is the only thing GitHub holds, and a person applies it. Which tickets are taken comes from Redis, the registry the factories already keep: a ticket is hidden while it has a live `CLOUDRUN` or `REMOTERUN`, a run that handed its pull request to GitHub, an order held in a `CLOUDQUEUE`, or an order this node sent since it started. That last claim lasts 15 minutes (`SESSION_CLAIM_TTL_SEC`): if no run, queue entry, or settled row has appeared by then, the order is taken to have been lost and the ticket comes back. Claims apply only in WORK_ORDER mode. COMMAND and TARGET presses are not dispatches, so they do not claim.

A row is the issue. It has no lamp. A ticket whose newest order ended in `startup_error` or `error` stays on the board, and its tooltip names the reason (`could not start` or `run failed`); the same click dispatches it again in WORK_ORDER mode. The connection lamp's tooltip counts those (`2 agent-ready issue(s), 1 failed`). A cancelled or rejected order returns the ticket unmarked. If Redis cannot be read the poll reports that on the lamp and lists nothing, because a guess could start a second agent on a taken ticket. An issue that loses the watched label leaves the board on the next poll.

A ticket whose pull request is closed without merging stays hidden: the run holds it until its hash is gone. Merging closes the issue through `.github/workflows/issue-lifecycle.yml`.

`MAX_DEPTH` is the same setting Merge Resolver uses (default 2, limit 20). The ticket well reserves that many rows, so the node keeps its height as issues arrive and leave, then scrolls. A poll that returns more issues than the cap still seats every issue; nothing is dropped, blocked, or rejected. The depth field on the label row is what Capture writes back.

If nothing is listening on a cabled work-order input (Task Stage or the factory is not running), the dispatch is refused with `WorkUndelivered`: the connection lamp says *Not delivered*, the ticket stays, and nothing is claimed. When only some inputs were reached, those orders are claimed and the ticket leaves. An unexpected error in a poll shows as `Poll failed: …` on the lamp and in the canvas log; the next poll still runs.

GitHub reads live in `samdesk_contracts.human_gate`.

The logic is `issue_selector_model.py` (a graph runner hosts it headless); `issue_selector_app.py` is the view. While the graph is in the running set (`RUNNER:GRAPHS`), the canvas copy of this board is view only: it does not poll, claim, or send, and its status says which runner owns it (`source/contracts/redis/runner.md`, "Boards").
