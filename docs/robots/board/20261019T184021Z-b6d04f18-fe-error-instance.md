# log_fe_error

- module: samdesk_contracts.node_logging
- signature: log_fe_error(node, message, exc=None, *, instance=None) -> None; clear_fe_error(node, *, instance=None) -> None
- when: An FE that paints a failure also writes one `samdesk.canvas` line, `{node}: {message}`, into `metrics/{session}/canvas.md`. Pass `instance` as the hosted tag (`tag_prefix` / `_root_tag`). The same instance and message is skipped until `clear_fe_error` for that tag, or the message changes. Two dropped nodes of one type do not share that memory, so a healthy Git poll cannot re-arm a sibling that is still failing. Omit `instance` only when `node` is already unique per owner (the frame pump's callback name includes the owner id).
- replaces: log_fe_error(node, message, exc=None) and clear_fe_error(node), which keyed the "already logged" memory by the type name alone (`"git"`, `"work_dispatcher"`, `"pr_manager"`, …)

Callers that pass their tag: Git, WorkDispatcher, PRManager (`open_pr_url` forwards `instance`), GitIssueBuilder, AutoIntegrate, CloudFactory (`_report_error` / `_on_frame`; CloudRemote inherits those).
