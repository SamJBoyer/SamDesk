# Merge Resolver

A person sends CursorCloudFactory at an open pull request GitHub marks
`mergeable: false`.

The repo URL comes from a REPO input. A TARGET input names the base branch the
board reads. Gh Access Node's branch dropdown is the source. A cabled branch
is the `base` passed to `list_merge_prs`, and the fallback when a row has no
base of its own. With no TARGET cable, or a blank one, the board lists
conflicting pulls into every base. It does not assume `dev`, and it does not
substitute the repository's default branch. A TARGET that is `#N` or an issue
URL is not a branch: the board ignores it, lists every base, and the status
tooltip says so. Changing TARGET clears rows from the previous base. The next
WHEN poll reads the new one. Cabling TARGET does not fetch by itself.

A WHEN input (`poll_remote`) fetches the remote when a WHEN cable fires. There
is no timer. A connection lamp and a depth field size the list. The lamp
is green when the read lands, pulsing blue while it is in flight, and red
when GitHub cannot be reached. No cable leaves it red. The hover text is
`green: connected · blue: connecting · red: error`, then the base being read
(`base main`, or `every base`). The TARGET row shows that same base. A long
branch is shortened on the face; the tooltip keeps the whole name.

The status line reads `Connected · N conflicts` in the warning colour (orange):
conflicts waiting for a fix are this node's normal work, so they are a
`warning` tone and `describe_graph` does not list them under "Needs attention".
It was red before. Blue (`fixing`) is unchanged. Faults (unsupported repo URL,
GitHub unreachable, not delivered, Redis publish failed, cannot dispatch, no PR
branch, no WORK_ORDER input) stay red and are listed there.

The list reserves that many rows
whether or not they are filled, and scrolls past them. A row is the pull.
It has no status lamp. A pull with no head branch stays visible and its
button stays disabled. Clicking a conflicting row publishes a
WORK hash on the work_order cable (the repo and the request together, no model) whose `ref` is that pull request's branch. It also sets `fixes_pr`, the pull's number, so a pull whose head is `dev`
or `main` is still treated as a fix. The ticket leaves the board once that
dispatch lands. Each poll rebuilds what is in hand from the factory registry in Redis
(`samdesk_contracts.wire.claims`, the same reader IssueSelector uses): a
live run, a queued remote order, or an order this process sent in the last 15
minutes keeps the pull off the board, so a canvas restart or a re-cable does not send a second
agent. A fix whose newest order failed puts the ticket back, and its tooltip names the
reason (`last fix: run failed`). A fix that handed its pull request to GitHub
frees the claim; if GitHub still marks the pull conflicting it needs another
agent and the ticket returns. A null `mergeable` is GitHub still scoring, not a resolved conflict,
so a sent pull stays off the board until the score lands. When Redis cannot be read the
board keeps its own marks until the next poll that can.

If nothing is listening on a cabled input, the dispatch is refused with
`WorkUndelivered` and the lamp tooltip says *Not delivered*; the ticket stays.
If only some inputs were reached, the ticket still leaves. An unexpected error in a poll
shows as `Poll failed: …` and the next poll still runs.

`list_merge_prs` in `samdesk_contracts.human_gate` reads GitHub's
`mergeable` field. `false` is this queue. A pull GitHub has not scored yet
stays off the board. Callers that pass `unscored` can tell that gap from a
pull that left. A failed read is an error, not an empty queue.

The logic is `merge_resolver_model.py` (a graph runner hosts it headless); `merge_resolver_app.py` is the view. The view sends actions to that runner. Polling and dispatch continue when the canvas switches graphs.
