# Tests on `dev` that fail independent of any node change

Seen 2026-09-24 in a cloud VM, on a clean `dev` checkout (one test per
process to dodge `canvas_context_recreate_segfault.md`).

- `tests/test_nodeflow.py::test_t1_dispatch_writes_the_work_contract`,
  `test_t2_per_row_model_combo_reaches_the_payload`, and
  `tests/test_work_dispatcher_sequence.py::test_model_levels_map_onto_wire_ids`
  expect effort-suffixed wire ids (`grok-4.7-xhigh`, `claude-opus-5-5-high`)
  but WorkDispatcher now sends the bare model id (`grok-4.7`,
  `claude-opus-5-5`). Either the tests or the level → wire mapping is stale.
- `tests/test_nodeflow.py::test_t4_mergeable_pr_populates_a_pr_row`,
  `test_t5c_a_native_mergeable_pr_without_a_check_is_listed`, and
  `test_t8_full_chain_from_dispatch_to_mergeable_pr` die with
  `TypeError: argument of type 'NoneType' is not iterable` while reading a
  PRManager row.
- `tests/test_redis_provision.py` fails at collection:
  `DEFAULT_REDIS_PORT` is no longer exported by
  `megadesk_contracts.supervisor_client`.
