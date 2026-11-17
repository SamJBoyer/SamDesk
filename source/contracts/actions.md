# Node actions

`samdesk_contracts.actions` is the machine-readable half of a node's `API.md`. A node declares its public calls, its pins, and one summary sentence as data, and a host can then list, validate, and call them without importing the node by name. The MCP server (`source/engine/samdesk_engine/mcp/`) is that host today.

The contract adds no call. It describes the calls `API.md` already documents. A new public call still needs a person's approval (`docs/policies/node-style.md`), then a line in `API.md`, then a `NodeAction`.

## Types

`ActionParam(name, type, description, required=True, enum=None)` is one argument after `tag_prefix`. `type` is one of `str`, `int`, `float`, `bool`, `list[str]`.

`NodeAction(name, fn, summary, params=(), returns="", read_only=False, destructive=False, external=False)` is one call.

- `name` is the spelling in `API.md` (`LIST_TICKETS`, or `set_gh_url` where the document uses lower case).
- `fn` is a dotted path (`ticket_dispatcher_app.list_tickets`) or the callable. It takes the hosted `tag_prefix` first, then `params` by name.
- `read_only` means the call changes nothing.
- `destructive` means it removes or cancels something.
- `external` means it reaches outside SamDesk: a GitHub write, a Cursor cloud-agent launch or abort, anything that costs money or opens a pull request. A dispatch that leads a factory to launch an agent is external.
- A read-only action is neither destructive nor external; the constructor refuses that combination.

`PinSpec(name, kind, role, required=False, description="")` is one pin the node builds. `required` marks a pin the node cannot work without; `describe_graph` lists it under "Needs attention" while it is unconnected.

`FeSpec` carries them as `actions`, `summary`, and `pins`. All three default to empty, so a node that declares nothing still loads.

## Where a node declares them

One module beside the entry point, named for the node (`ticket_dispatcher_actions.py`), because every node directory shares one import path and fifteen modules named `actions` would collide. It exports `ACTIONS`, `PINS`, and `SUMMARY`, and `get_fe_spec` passes them to `FeSpec`. The module holds data only: `fn` is a string, so declaring an action imports nothing.

## The parity rule

`tests/test_action_parity.py` (headless) checks every catalog node:

- the set of `NodeAction.name`s equals the set of calls in `API.md`;
- every `fn` resolves;
- every parameter name matches the Python signature, in order, and the argument list `API.md` prints when it prints one;
- the node has a one-sentence `summary`, and its pins have known kinds.

A call in `API.md` is a line inside `<API>…</API>` that starts with `NAME(` or is a bare `NAME` in capitals (`documented_calls`). `tests/test_mcp_nodes.py` (canvas) also hosts every node and checks that the declared pins are the pins it builds.

## Using an action

```python
action = find_action(spec.actions, "send_ticket")   # case is ignored
kwargs = action.check_args({"ticket_id": "12"})      # ActionError names what is accepted
result = action.resolve()(tag_prefix, **kwargs)      # on the frame thread
```

`action.input_schema()` is the JSON Schema of the arguments and `action.hints()` gives the three flags in MCP's vocabulary (`readOnlyHint`, `destructiveHint`, `openWorldHint`).
