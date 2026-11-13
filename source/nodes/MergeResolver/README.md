# Merge Resolver

A person sends CursorCloudFactory at an open pull request GitHub marks
`mergeable: false`.

The repo URL comes from a GH sink. A WHEN sink (`poll_remote`) fetches the
remote when a WHEN cable fires. There is no timer. A connection
lamp and a depth field size the list. The list reserves that many rows
whether or not they are filled, and scrolls past them. Clicking a conflicting row publishes a
WHATWHY hash (the repo and the request together, no model) whose `ref` is that pull request's branch. The row stays on the
board (it also sets `fixes_pr`, the pull's number, so a pull whose head is `dev`
or `main` is still treated as a fix) as *fixing* (pulsing, disarmed) so the next poll cannot send a second
agent. A null `mergeable` is GitHub still scoring, not a resolved conflict,
so that row stays fixing until the score lands. The mark drops when GitHub
scores the pull mergeable, or when the pull is gone.

If nothing is listening on a cabled sink, the dispatch is refused with
`WorkUndelivered` and the status line says *Not delivered*; if only some sinks
were reached, the row still goes to *fixing*. An unexpected error in a poll
shows as `Poll failed: …` and the next poll still runs.

`list_merge_prs` in `samdesk_contracts.human_gate` reads GitHub's
`mergeable` field. `false` is this queue. A pull GitHub has not scored yet
stays off the board. Callers that pass `unscored` can tell that gap from a
pull that left. A failed read is an error, not an empty queue.
