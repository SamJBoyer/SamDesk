# Runners W0: protocol and node-model contract

## Issue

#493, wave 0 of the graph runners project (#492): write down the Redis protocol between the Supervisor, graph runners, and the canvas viewer, the `NodeModel` contract, and how today's cable kinds and wire contracts map onto a headless bus. Two earlier attempts (#508, #512) were closed so this could start over; nothing here builds on them.

## Change

- `source/contracts/redis/runner.md` is the design record: keys, `v` = `"1"`, request / reply with per-request reply streams, deadlines, lifecycle, control, back-end requests, snapshots, events, viewer attach, actions, design commands, heartbeat, errors, the node model, the cable mapping, and a list of decisions for owner review.
- `samdesk_contracts.runner` (pure): `protocol.py` (builders for every op, `parse_request` / `parse_reply` / snapshot / event / heartbeat parsers, `ProtocolError` with an error code, `is_expired`), `model.py` (`NodeModel`, `ModelContext`, `ModelPort`, `ModelSpec`, `check_model_class`), `kinds.py` (the one list of cable kinds and their bus class).
- `samdesk_ui.cables.PIN_KINDS` and `ADDRESSING_KINDS` are now imported from `samdesk_contracts.runner.kinds` (same values). No other code changed. No wire contract, graph file format, or Supervisor behavior changed. Nothing writes `RUNNER:*` yet.
- `tests/test_runner_contract.py` (headless, no Redis): every op round-trips, version and field validation, deadlines, replies, snapshots, events, kind agreement with `samdesk_ui` and `graph_model`'s legacy rewrite, every tracked graph's members and connections pass the record validators, and a test model through a fake port.

## Things a later wave needs to know

- Five request streams split by writer: `RUNNER:LIFECYCLE` and `RUNNER:DESIGN:<graph>` (human), `RUNNER:ACTION:<graph>` (operator), `RUNNER:BACKEND` (runner), `RUNNER:CONTROL:<graph>` (Supervisor). Replies go to `RUNNER:REPLY:<id>`, read from `0`, TTL 60 s.
- Deadline = stream entry id time + `timeout_ms`, checked against Redis `TIME`. An expired request is replied `expired` and never executed. A requester timeout means "unknown"; actions are never retried.
- Back-ends follow the running set: lifecycle stop stops them, reload and runner crashes keep them, the view never matters. `ensure` is refused with `conflict` when another running graph holds that member id.
- Design commands persist the graph file atomically after each command; `save` captures model parameters. Member snapshots and `member` events carry the whole snapshot, so attach is cursor → `HGETALL` → `XREAD`.
- A model's actions are its existing `ACTIONS` tuple; the method is the last dotted part of `fn`. View-only inputs are `inputs`, never public. `address_sink` models (Task Stage, Switch) get `on_address`; factories leave it off because their back-end listens on `WORK:<member_id>`.
- Runner heartbeat `RUNNER:HB:<graph>` uses `NODEHB`'s 5 s / 15 s numbers. A runner exits after 20 s without Redis or without `SUPERVISOR:ALIVE`.

## Tests

Windows host, repo `.venv`, Redis on 6391: `pytest tests/test_runner_contract.py tests/test_package_boundaries.py` 58 passed; `pytest -m "not canvas" --ignore=tests/test_task_stage_face.py` 1144 passed, 1 failed (`test_wire_contract::test_prompt_payload_inlines_picture_bytes`: `cursor_sdk` is not installed in that venv, unrelated), 8 skipped. Canvas subsets `test_cables`, `test_cable_mux`, `test_folder_cable`, `test_canvas_lockin` pass. `test_task_stage_face.py` needs Pillow, which that venv lacks.

## Notes

`docs/robots/ROBOTS.md` was not edited. It should gain a "Graph runners" pointer to `redis/runner.md` when the board is consolidated.
