# Model state survives a clean stop; a held order keeps its claim

## Issue

#551 (project #548, wave 0). `_control_stop` deleted every `RUNNER:MEMBER` hash, so a close/open or stop/start lost TaskStage `held` (and orphaned its WORK hash), WorkOrderStage `published` (the next WHEN re-sent the trio), factory `dismissed`, and IssueSelector / MergeResolver session claims. Separately, a held order showed as free in IssueSelector after `SESSION_CLAIM_TTL_SEC` (15 minutes), and a second press replaced the held order silently. Branch `claude/551-state-survives-stop`.

## The persistence choice: a separate single-use `RUNNER:KEPT` hash

Options weighed:

1. Keep the `RUNNER:MEMBER` hashes on stop. Rejected: viewers, the graphs panel, the MCP and the Supervisor's backstop and start-up cleanup all treat `RUNNER:MEMBER:<graph>:*` as "the live graph". A hash left after `stop` looks like a live member of a graph with no runner, and the Supervisor's `_delete_runner_keys` and `sweep_runner_keys` would have to learn which hashes to spare. Their meaning (a crash restore, `RUNNER:STATE` is gone) would blur.
2. Persist elsewhere (a file next to the graph). Rejected: state is runtime, "never saved in the file" (runner.md), and a file in the graphs home is copied by save-as, which is exactly how a held order would reach two graphs.
3. A separate hash `RUNNER:KEPT:<graph>:<member_id>`, written once by the runner at a clean stop (the member snapshot), read once at the next load, deleted as it is read. Chosen.

Why single use: after the member hash is written, the member hash is again the live copy and a crash restores that. If the next stop is a kill rather than a clean stop, the old kept copy would otherwise bring back state older than the last write (a held order already sent). Crash path is unchanged and still wins over a kept copy for the same member.

Why a TTL (30 days): a graph file deleted outside the canvas leaves kept keys nobody will read.

## Lifecycle cases (contract: `source/contracts/redis/runner.md`, "State across a stop")

- Member deleted: `remove_member` deletes the kept key as well as the member hash; a kept key for a member not in the file is read and dropped at load.
- Graph deleted: the canvas's Delete Graph now sends lifecycle `stop` with the new optional `forget=true`; the Supervisor deletes the graph's `RUNNER:KEPT` keys after the runner stops. MCP `close_graph` does not forget.
- Graph renamed or saved as: keys are by graph name, so the copy starts fresh. It shares member ids but must not inherit a held order. The old graph's keys stay for it (or expire).
- Node type change: the kept `node_name` must match (`canonical_node_name`), as for crash restore; otherwise the state is dropped. A reused member id for another node starts fresh.
- No model, `error` status, or empty `state()`: nothing is kept.

## Review fixes (follow-up commit)

- Blocker: a `held_by` mark could claim an issue forever. The mark is now `<graph>:<member_id>` and `issue_claims` counts it only while `RUNNER:MEMBER:<holder>` or `RUNNER:KEPT:<holder>` exists, so a deleted member, deleted or renamed graph, expired keep, or a failed unmark lapses by itself (one lifetime: the 30-day keep). It is also cleared explicitly on `remove_member` (a model `forget()` hook, which TaskStage implements) and on forget / new-file (`work.release_holds`). Known remaining case: a crashed runner's member hash stays until it restarts or the Engine restarts, so its held order stays claimed meanwhile (intended: the order is still in hand).
- S1: kept keys are deleted only after the member's hash was flushed (`_consume_kept`), so a crash during load keeps them.
- S2: a stale keep could return under a new graph of the same name. New (`lifecycle start create=true`) and the canvas's Save As now clear that name's keep keys and holds. Member ids are `uuid4`, so unrelated graphs do not collide; the real risk is copies of one graph (Save As shares ids), which this covers. Editing a file by hand onto a name is not covered; the TTL bounds it.
- Nit: `_keep_states` writes per member, so one failing member does not discard the rest.
- Added tests: holder deleted, keep expired (claim lapses), forget (clears marks and keeps, other graph untouched), new graph under an old name, crash between take and flush, Redis failure during the unmark, `release_holds`.

## Claims

- `wire.work.HELD_BY_FIELD` (`held_by`): TaskStage sets it on the WORK hash (value: its member id) when it holds an order, clears it when it sends or replaces the order, and sets it again on `start` for a restored held order. `issue_claims` counts such an order as claimed with no time limit (a WORK hash with `held_by` and no run). The 15 minute window still bounds an order no stage holds. Marking goes through the `redis_connect` io name (best effort: a failed mark never loses the order). `assemble_package` drops `held_by` from the forwarded package.
- A newer order replacing a held one now un-marks the old (it is free again) and sets the note `replaced held order <id>`, shown in the order row's tooltip.

## Tests

- `tests/test_graph_runner.py` (Redis): stop then start restores state; node-type change and deleted member get nothing; kept key is single use and has a TTL; `remove_member` drops the kept key.
- `tests/test_supervisor_runners.py` (Redis): `forget=true` deletes kept keys, a plain stop does not, a graph whose name starts the same is untouched.
- `tests/test_issue_lifecycle.py` (Redis): a held order stays claimed past the TTL with an injected clock; releasing the mark frees it.
- `tests/test_stage_models.py` (fake Redis): held mark, replacement note, restored held order re-marked on start, WorkOrderStage `published` round trip. `tests/test_runner_contract.py`: `forget` request, `kept_key`.
- Ran locally without Redis: `test_stage_models.py`, `test_runner_contract.py` pass; Redis-marked tests were skipped here and are left to CI.

## Follow-ups

- Factory `dismissed` and the claim maps ride the same mechanism through each model's `state()`; no node change was needed beyond TaskStage.
