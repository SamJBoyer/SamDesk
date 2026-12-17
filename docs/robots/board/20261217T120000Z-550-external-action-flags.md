# External flags on every dispatching action; operator skill refresh

## Issue

#550 (project #548, wave 0). Branch `claude/550-external-action-flags`, PR into `dev`.

## Changes

- `external=True` added to Branch Selector `SEND_TICKETS`, Task Stage `STAMP` and Pulse `PULSE`. Each can start a factory launch downstream, and the MCP instructions say to tell the user before an external action.
- Sweep of every `*_actions.py`: the other launch/abort/merge/GitHub-write actions (Issue Selector `SEND_TICKETS`, MergeResolver `SEND_TICKET`, IssueBuilder `FILE_ISSUE`, CursorCloudFactory `ABORT_CLOUD_AGENT`, CursorRemoteFactory `abort_cloud_agent` and `select_available_remote`) were already flagged. Nothing else found. `REMOVE_QUEUED_ORDER` only cancels an order that never launched, so it stays destructive but not external.
- `.cursor/skills/samdesk-operator/SKILL.md`: the external list in the Dispatch section; the Known quirks list (all cited issues were closed) replaced by current quirks: `close_graph` stops factory back-ends and ends follow-up of in-flight agents, worker-backed actions (`POLL_REMOTE`, `FILE_ISSUE`) return `None` so confirm with `wait`/`read_node`, and `get_logs node='runner-<graph>'` for graph-level faults.

## Tests

- New `tests/test_external_action_flags.py` (headless): each dispatcher is external; unflagged actions with dispatch-like names fail; every action on a watched node must be in the reviewed EXTERNAL or INTERNAL set, so a new dispatcher is noticed.
- Ran it with `tests/test_action_parity.py` in an out-of-repo venv: 74 passed. Redis-backed suites were not run.

## Follow-ups

- Saved graphs are unaffected: `external` is metadata only.
