# test suite stale cleanup and lock-in coverage

## What changed

Stale or vacuous asserts were removed and lock-in tests added before the
structural refactor. Tests only; no `source/` file changed.

- `tests/test_secret_policy.py`: the tracked-graph credential and host-path scan
  globs `graphs/` recursively, so `graphs/modules/*.json` is covered.
- `tests/test_graph_bar.py`: the MergeResolver member is built with its one
  declared parameter (`MAX_DEPTH`) and the test asserts it reaches the widget.
  The supervisor-switch test uses `CursorRemoteFactory` (a real back-end that no
  member names) in place of the invented `voice_deck`, and asserts it is neither
  killed nor launched.
- `tests/test_canvas_harness.py`: the always-true "gone" string asserts are
  deleted. The catalog test now requires the catalog to equal the node folders
  with a `SamDesk.nodes` entry point, and every one has a catalog button.
- `tests/test_node_icons.py`: the pinned nine-node `_MARKS` list and the
  `agent` / `squad` asserts are gone. One test covers every discovered front-end:
  an icon file that exists, or a generated icon that is not flat, is stable, and
  differs from every other node's. Another fails on a mark for a node that is no
  longer installed. Color checks are property checks, not pixel coordinates.
- `tests/test_discovery.py`: `iter_node_manifests` and `discover_frontends` must
  equal the folders under `source/nodes` read off the filesystem with `tomllib`.
- `tests/test_wire_contract.py`: `test_dispatcher_app` joins the shared
  `dispatch_to_connected_sinks` check. `prompt_payload` with a picture is pinned
  to `cursor_sdk.UserMessage` / `SDKImage` (base64 data, no url), and the dict
  shape is pinned separately with `cursor_sdk` made unimportable.
- `tests/test_exec_specs.py`: the vacuous "no `get_tool_spec`" test is now
  `discover_tools() == {}`. A new per-node test checks every node's FE spec
  against its `parameters.yaml`, its back-end, and its kind.
- `tests/test_pulse_node.py`: renamed `test_when_pins_accept_a_match_and_refuse_gh`
  (the pin kind is `gh`).
- New `tests/test_legacy_aliases.py`: each legacy id maps to its installed
  PascalCase node; `pr_manager` has no alias and no node. A legacy-id graph loads
  headlessly through `GraphModel`, and a save writes the current names.
- New `tests/test_tracked_graphs.py`: every graph under `graphs/` (and
  `graphs/modules/`) reads, names only installed nodes and declared parameters,
  joins compatible pin kinds, and builds with every member hosted. All pass.
- New `tests/test_test_dispatcher_flow.py`: repo and PR-list failure paths, bad
  or missing skill files refusing to dispatch, `skills_root` isolation, and
  `poll_remote` waking exactly one fetch.

## Notes for the next agent

- A graph member saved with no parameters resolves through
  `engine.samdesk_registry._FRONTENDS`, which the canvas fills at boot. A test
  that calls `GraphModel.load` headlessly must fill it first (see the `registry`
  fixture in `tests/test_legacy_aliases.py`), or those members come back as "not
  installed".
- `GraphModel` now keeps a node it cannot host (`opaque_members`,
  `opaque_connections`) and writes it back on save. `test_legacy_aliases.py` pins
  that for `pr_manager`.
- `tests/test_canvas_harness.py::test_delete_key_removes_the_member_from_the_model`
  failed before these edits on the Windows host: after `NodeDriver.close()` the
  member is still in the model. Not changed here.
- `tests/test_graph_switch_backends.py` still uses `voice_deck` and
  `machine_factory` as invented endpoints; another owner has that file.
- `tests/test_graph_bar.py::_ticket_graph` still saves its repo cable with pin
  and kind `git`. That is covered as a legacy seat elsewhere, so it was left.
- `tests/conftest.py` still builds the `harness` graphs home as `Graphs`; the
  folder is `graphs` now.
