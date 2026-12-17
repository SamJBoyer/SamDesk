# 549: Work Stage retries only the sinks that missed the order

Done for #549 (project #548, wave 0).

- `WorkOrderStage._publish` used to set `undelivered` on `WorkUndelivered` and ignore which sinks took the order, so the next WHEN re-sent to every sink. A Pulse on WHEN with a late sink meant a duplicate order (a paid agent) per pulse on the healthy sinks.
- `WorkUndelivered` now carries `delivered_inputs` and `missed_inputs` (sink input ids). `dispatch_to_inputs`, `Bus.dispatch`, the model port `dispatch` and `NodeModel.emit_work` take an optional `only` (sink ids); it is passed to a port only on a retry, so ports without it keep working.
- The model keeps `pending_inputs`; a retry posts to those only and shrinks the set. Once nothing is pending it marks the trio published. If every pending sink was uncabled meanwhile, the trio is marked published too.
- Test: `test_work_stage_retries_only_the_sinks_that_missed_the_order` in `tests/test_stage_models.py` (two sinks, one not listening, three WHENs; the healthy sink gets one WORK).
- Not run locally: Redis-backed tests (`tests/test_work_order_stage.py`, canvas); CI is the gate.
