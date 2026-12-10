# Branch Selector

A person picks a branch. A press on the row broadcasts that name on TARGET, then fires WHEN once. A right-click on the row only highlights it: the name goes on TARGET (and again at start, if a highlight is saved), and WHEN does not fire. A seated TARGET cable therefore always carries the highlighted branch, so a Work Stage downstream is never "missing" a target it is cabled to; it still dispatches only on a WHEN. The highlighted row is marked with a leading `>`.

The repo URL comes from a REPO input. A WHEN input (`poll_remote`) fetches the remote when a WHEN cable fires. There is no timer. Changing the repo cable clears the board. A poll result is applied only for the URL it was fetched for.

The header has three boxes and a depth field. **PR** off lists every branch; Green and Red are greyed and cannot be changed. **PR** on lists only branches with an open pull request. **Green** keeps pulls GitHub marks `mergeable: true`. **Red** keeps `mergeable: false`. Neither box, with PR on, shows every open pull, including ones GitHub has not scored (`mergeable: null`). Both boxes show the scored pulls and leave the unscored ones off. A row is the branch name, and, when it has a pull, the number and a lamp: green mergeable, red conflicting, blue still scoring. The status lamp beside the header is the remote: red until a poll connects, pulsing blue while that poll is in flight, green when the list lands. A rate limit is that same red lamp. The log says rate limit.

`PR`, `GREEN`, `RED`, and `MAX_DEPTH` are the saved parameters. `MAX_DEPTH` matches the other boards (default 2, limit 20). The well reserves that many rows, then scrolls.

GitHub reads live in `samdesk_contracts.human_gate`: `list_branches` and `list_open_prs` (with `resolve_mergeable`, because the list endpoint leaves `mergeable` null). Both send the stored ETag. A 304 keeps the list. A rate limit keeps the list and the log says so; it does not clear the board.

This node used to be Test Dispatcher. It sent a selected local skill as a work order per pull and held the row while that order was in hand. That path is gone. The same job is composed: Branch Selector broadcasts the branch on TARGET, a Cursor Skill node supplies COMMAND, and those feed Work Stage, then Task Stage. A graph saved as `TestDispatcher` loads as `BranchSelector`. `SKILL` is no longer a parameter and is dropped on load.

The logic is `branch_selector_model.py` (a graph runner hosts it headless); `branch_selector_app.py` is the view. The view sends actions to that runner. Polling and dispatch continue when the canvas switches graphs.
