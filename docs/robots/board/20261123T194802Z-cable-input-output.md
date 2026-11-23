# Cable ends: sink is input, source is output

## Issue

A cable that enters a node was called a sink. A cable that leaves a node was called a source. The project now uses input and output for those two ends.

## Change

- Receiving ends are inputs. Emitting ends are outputs. That covers identifiers, comments, fault text, node docs, and the demo script. Examples: `dispatch_to_connected_inputs`, `connected_addressed_inputs`, `connected_work_inputs`, `CableGraph.addressed_inputs`, `CableGraph.work_inputs`, `CableGraph._inputs_snapshot`, `live_inputs`, `set_input_id`, `pull_outputs_right`. Factory managers listen as `input_id`. `WorkUndelivered.input_id` replaces `.sink_id`.
- A WORK hash stores `input_id`. `dispatch_work` writes that field only. Readers (`list_work`, Switch, TaskStage, both factories) use `input_id` and, when it is absent, `sink_id`, so a hash already in Redis still addresses the same member. A payload copied forward drops both keys before dispatch. `dispatch_to_connected_inputs` stamps `output_id` with the emitting member id.
- Fault text: `no input`, `no WORK_ORDER input`, `no TASK input`, `no input on the`, `input not listening`, `WORK input`.
- Pin roles stay `in` and `out`. Saved graph keys stay `src` and `dst`, including MCP connect arguments `src_member_id`, `src_pin`, `dst_member_id`, `dst_pin`. The `source/` tree, `resolve_source_root`, `SAMDESK_SOURCE_ROOT`, secret `token_source`, log stems, preview `--source`, and the transcript stream (`_observe_source`, `"source": "conversation"`) are not cable ends and were left.

## Notes

`docs/robots/ROBOTS.md` was not edited. It still says `dispatch_to_connected_sinks`, `connected_folder(sink_node_tag)`, `CableGraph._sinks_snapshot`, `addressed_sinks`, and `WORK:<sink_id>`. Those names are now `dispatch_to_connected_inputs`, `connected_folder(input_node_tag)`, `CableGraph._inputs_snapshot`, `addressed_inputs`, and `WORK:<input_id>`. Older board cards keep the words they were written with.

Headless pytest: 1089 passed. Canvas pytest under Xvfb: 370 passed, 1 skipped (the known Dear PyGui context skip). `test_unregister_stops_only_that_callback` failed once in that run (17 ticks, wanted 18) and passed alone. It does not touch cables.
