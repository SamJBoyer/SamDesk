# Gate public API

Task note, not a function card.

**Issue.** WorkDispatcher, AutoIntegrate, and PRManager listed `LIST_TICKETS`, `SEND_TICKET`, `CHANGE_TARGET_LABEL`, and `POLL_REMOTE` in `API.md`, but the app modules only defined `poll_remote(tag_prefix)`. An agent could fire a poll and could not list or send a ticket. PRManager's pull, open, VS Code, Cursor, reject, and dismiss buttons had no `API.md` entries, so those actions were only reachable from the UI.

**Change.** Each documented name is a module-level `fn(tag_prefix, …)` on the app module, re-exported from the node entry, and delegated to the same handler the button uses. Ids come from `LIST_TICKETS`. A missing host returns `[]` or `False`.

- module: work_dispatcher_app
  - `list_tickets(tag_prefix) -> [{id, title, url, failed, reason}, ...]`
  - `send_ticket(tag_prefix, ticket_id) -> bool`
  - `change_target_label(tag_prefix, label) -> bool`
  - `poll_remote(tag_prefix) -> None` (unchanged)
- module: auto_integrate_app
  - `list_tickets(tag_prefix) -> [{id, title, url, branch, base, fixing}, ...]`
  - `send_ticket(tag_prefix, ticket_id) -> bool`
  - `poll_remote(tag_prefix) -> None` (unchanged)
- module: pr_manager_app
  - `list_tickets(tag_prefix) -> [{id, title, pr_url, repo_url, pulled}, ...]`
  - `open_pr(tag_prefix, ticket_id) -> bool`
  - `pull(tag_prefix, ticket_id) -> bool`
  - `vscode(tag_prefix, ticket_id) -> bool`
  - `cursor(tag_prefix, ticket_id) -> bool`
  - `reject(tag_prefix, ticket_id) -> bool`
  - `dismiss(tag_prefix, ticket_id) -> bool`
  - `poll_remote(tag_prefix) -> None` (unchanged)

`SEND_TICKET` is false when the id is absent, AutoIntegrate already has that pull in hand, or the WORK publish does not land. `CHANGE_TARGET_LABEL` stores the label and clears the board; the next `POLL_REMOTE` fetches. A blank label becomes `agent-ready`. `PULL`, `VSCODE`, `CURSOR`, and `REJECT` queue the existing worker. `OPEN_PR`, and a `VSCODE` or `CURSOR` call that already has a checkout, finish on the caller. `DISMISS` hides the row locally.
