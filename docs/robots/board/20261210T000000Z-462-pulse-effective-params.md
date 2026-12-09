# Pulse up to 3600 s; MCP reports effective parameters

## Issue

#462 (`samdesk-heal`): `add_node(Pulse, TIMER_SEC=300)` produced a 60 s pulse and nothing said so. Owner decisions: (a) MCP reports the effective values and flags what a node changed; (b) Pulse allows intervals up to 3600 s. Branch `claude/462-pulse-effective-params`, PR into `dev`.

## Changes

- `source/nodes/Pulse/pulse_model.py`: `MAX_INTERVAL` is 3600.0 (minimum stays 0.05). The `set_timer` summary says 0.05..3600. The face reads `MAX_INTERVAL` for `max_value`; it gained `step_fast=10.0` so ctrl-click steps are useful at minutes. `"%.2f"` of 3600 fits the 160 px field.
- `source/engine/samdesk_engine/mcp/workspace.py`: `add_node` and `set_parameters` read the member's parameters back from `RUNNER:STATE` (the design document, at the reply's `rev`) and return `parameters` (effective) plus `adjusted: {NAME: {requested, effective}}`. Numbers compare as numbers, so `300` against `300.0` is not an adjustment. Generic: no node knowledge.
- `tools.py`: the text of both tools names the adjustments; output schemas and descriptions updated. MCP `README.md` and the `samdesk-operator` skill (Pulse range, quirk list) updated.

## Where the clamp is reflected

No runner change was needed. The model normalizes in `on_parameters` (`PulseModel._read_parameters` rewrites `self._parameters`), and the runner stores `record["parameters"] = member.parameters()` after `add_member` and `set_parameters` (`graph_runner.py`), so `RUNNER:STATE`, the member hash and the saved graph file already hold the effective value. What was missing was the MCP reply telling the caller it differed from the request.

## Tests

- `test_simple_source_models`: 300 kept, 5000 clamps to 3600, published and snapshot parameters are `3600.0`.
- `test_mcp_tools`: `test_pulse_takes_minutes_and_reports_a_clamp` (add and set, `adjusted`, the text note, saved file, no false adjustment for `300`).
