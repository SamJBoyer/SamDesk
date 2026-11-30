# Runner protocol v1

## Issue

Wave 0 of graph runners (#493, overview #492). The owner reviews this before wave 1. Deliver the Redis protocol, pure message builders and parsers, and the headless `NodeModel`. Do not start a runner, do not change the Supervisor, and do not change a wire contract or a saved graph.

## Change

`source/contracts/redis/runner.md` is the protocol. `samdesk_contracts.runner` builds and parses every message in it (`PROTOCOL_VERSION` is `"1"`). `NodeModel` and `ModelSpec` are in `runner/model.py`; the module docstring is the contract for pins, parameters, back-ends, and how a view binds to a snapshot. `PIN_KINDS` and `ADDRESSING_KINDS` now live in the contract. `samdesk_ui.cables` imports them. `UNCHANGED_WIRE` re-exports `WORK:`, `CLOUDRUN:`, and the other factory keys. Nothing writes a `RUNNER:*` key yet.

## Notes

Lifecycle (`RUNNER:LIFECYCLE`), design (`RUNNER:DESIGN:<graph>`), and operator actions (`RUNNER:ACTION:<graph>`) are different streams so a later project can limit writers without a field change. This project installs no Redis ACL and no persistence. `RUNNER:CONTROL:<graph>` is how the Supervisor asks a live runner to reload in process or to stop. Reload is not a kill: unsettled factory back-ends stay. An explicit graph stop ends those back-ends too. A runner that dies without a stop is reaped, and `factory_member_unsettled` decides which of its back-ends stay.

`place` is a design op beyond the original list. The graph file already stores `position`, `width`, and `height`, and a drag cannot be saved without a command that carries them. Resize is `place` with a size.

JSON cables have `on_json` / `emit_json`. The value, when, and address handlers are the other three. A gate is a value, not a WHEN.

Idempotency is `ReplyMemory` in the consumer process (120 s, not refreshed by a replay). It is not a Redis key. A retry after a timeout reuses the correlation id. The reply key expires after 60 s.

`graphs/RUNNING` is `{"graphs": ["ark"]}` with no `.json` suffix. `running_document` / `apply_running` only build that object. The file is not created here.

The graph JSON shape is unchanged. `graph_model._read_connection`, `samdesk_canvas.board.cables._SEAT_ON`, and `samdesk_engine.mcp.workspace._SEATS_ON` still carry their own copies. `tests/test_runner_contract.py` locks those copies to `KIND_ALIAS` and `SEAT_ON`. A later wave should import them instead of keeping the copies. Loading a graph does not rewrite the file; the next design command or `save` writes seated pin names and canonical kinds, which is what the canvas already does when it saves.

`samdesk_contracts.runner` imports no Dear PyGui, UI, canvas, or engine. `tests/test_package_boundaries.py` still holds. `docs/robots/ROBOTS.md` was not edited.
