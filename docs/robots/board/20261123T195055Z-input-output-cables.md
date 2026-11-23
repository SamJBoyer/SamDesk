# Replace sink and source with input and output

## Issue

A cable inputted into a node was a sink. A cable outputted from a node was a source. Callers, the WORK hash, and the status lines all used those words.

## Change

Those ends are inputs and outputs.

- Receiving end: `sink_id` is `input_id` (WORK hash field, `WorkUndelivered.input_id`, `list_work`, `dispatch_work`, `work_channel`, `cloudtarget_key`, `cloudqueue_key`, `CloudFactoryManager.input_id` / `set_input_id`). `connected_addressed_sinks` is `connected_addressed_inputs`. `dispatch_to_connected_sinks` is `dispatch_to_connected_inputs`. `addressed_sinks` / `work_sinks` are `addressed_inputs` / `work_inputs`. `live_sinks` is `live_inputs`. `CableGraph._sinks_snapshot` is `_inputs_snapshot`. Addressed records are `{"input_id", "graphtype"}`. Status text is `no WORK_ORDER input`, `no TASK input`, `no input`, `no input on the …`, and `input not listening`.
- Emitting end: `source_node_tag` is `output_node_tag`. `sink_node_tag` is `input_node_tag`. The WORK payload field `source_id` is `output_id`. `CableGraph._source_of` is `_output_of`. `pull_sources_right` is `pull_outputs_right`.
- Pin roles stay `in` and `out`. Link fields stay `src` and `dst`. Redis prefixes stay `WORK:`, `CLOUDTARGET:`, and `CLOUDQUEUE:`. The channel is still the member id (`WORK:<input_id>`).
- The `source/` tree, log stems, clone paths, and the trace field `"source": "conversation"` are unchanged. Fake member ids such as `remote-sink` are unchanged.

## Notes

`docs/robots/ROBOTS.md` was not edited. It still names `dispatch_to_connected_sinks`, `sink_id`, `sink_node_tag`, `addressed_sinks`, and `_sinks_snapshot`. Older board cards keep the names they were written with.

Headless pytest (`-m "not canvas"`): 1089 passed. Canvas pytest under Xvfb for the changed cable, stage, selector, factory, and MCP tests passed (50 in the cable files, then 125 in the rest; composed-chains ran in both).
