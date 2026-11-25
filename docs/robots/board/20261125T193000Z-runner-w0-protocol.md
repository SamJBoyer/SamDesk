# Runner protocol and node model (wave 0)

## Issue

Issue #493, under the target in #492. This blocks every later runner issue. The owner reviews the protocol before wave 1 is dispatched.

## Change

`source/contracts/redis/runner.md` is the protocol: key and stream names, the `v` field (`1`), and correlation-id request/reply with the requester's clock and an inclusive deadline. Lifecycle and design commands are on different streams from operator actions. There are no Redis ACLs and no persistence.

`samdesk_contracts.runner` builds and parses every message, and it holds `NodeModel`. The module docstring is the node-model contract. Nothing in that package imports Dear PyGui or opens Redis. `get_model_spec()` is the entry a node will expose; this wave does not walk the catalog.

Cable kinds have one list, in `samdesk_contracts.runner.cables`. `samdesk_ui.cables` imports `PIN_KINDS`, `ADDRESSING_KINDS`, and `kinds_compatible` from there. Graph load rewrites a saved kind with `canonical_kind`. The canvas and the MCP workspace seat old pin names with `LEGACY_PIN_NAMES`. `WORK:`, `CLOUDRUN`, `REMOTERUN`, and `SUPERVISOR:LAUNCHREQUEST` are unchanged. The graph JSON document is unchanged.

## Notes

A runner asks the Supervisor for a back-end on `RUNNER:BACKEND`. It does not write `SUPERVISOR:LAUNCHREQUEST`. The Supervisor adds `MEMBER_ID` when it builds the process environment.

Switching the canvas view sends no lifecycle message. An explicit lifecycle `stop`, and Engine shutdown, stop every back-end of that graph, including one with a live factory run. A `release` and a crash reap (heartbeat key gone) keep a member that `member_is_unsettled` reports. Unsettled means `CLOUDQUEUE:<member>` is non-empty, or a `WORK` hash for that member shares its `order_id` with a live `CLOUDRUN` or `REMOTERUN` (`queued`, `running`, or `cancel_pending` set). A `WORK` hash alone is not unsettled. On a crash, a live run whose `order_id` is on no `WORK` hash keeps back-ends that were ensure'd with `factory=true`. `settled` on the member snapshot is a hint for the view. The reap does not read it.

Kind `why` is still a live kind. The pin that used to be named `why` seats on `work_order`. `kinds_compatible` does not accept a legacy spelling; graph load rewrites the kind first.

Heartbeat matches a node back-end: 5 s refresh, 15 s TTL. A missing key means the runner is gone. A Redis error is not a missing key. A runner that cannot reach Redis logs `Redis down` and exits non-zero.

`graphs/RUNNING` is a JSON array of graph stems. The Supervisor writes it in a later wave. This wave only specifies it and provides `running_set_document` / `parse_running_set`.

`graphs/ark.json` already contains conflict markers and does not parse. That is not this change.

Wave 1 may import `samdesk_contracts` only. It should not copy `PIN_KINDS` or `kinds_compatible`.
