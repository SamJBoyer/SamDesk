# Cable values

Every cable carries a flat JSON dictionary of strings, except WHEN, which is a payload-less event. A producer holds its current value. A consumer reads that value when a WHEN fires, or when it paints its face. Nothing commits a value onto a cable.

This replaces the commit-on-keystroke / commit-on-click bus. That bus is why a seated TARGET or COMMAND cable showed `missing` until the supplier was triggered (#487).

This file is the rule, and the code follows it. [Where it lives](#where-it-lives) names the modules.

## Two cable classes

| Class | Kinds | Carries | Delivery |
|---|---|---|---|
| DATA | every kind except WHEN | one flat `dict[str, str]` | the producer holds its current value; consumers read on demand |
| WHEN | `when` | nothing | an event: `emit()` calls each cabled input's handler synchronously |

## DATA values

- A flat object: string keys, string values. No nesting, no lists, no numbers, no booleans, no null.
- The mapping round-trips through `json.dumps` / `json.loads` and through a Redis `HSET` / `HGETALL`. Same keys, same string values. Key order is not part of the value.
- Scalars are strings: `"true"` / `"false"`, `"123"`, `"0.42"`.
- A list is newline-separated values in one string. A value is not itself JSON.
- Richer data goes by reference: a value may be a path or a URL (an image, a packet on disk).
- An empty dictionary `{}` means the producer has nothing right now. It is a value. An unplugged pin is the absence of a cable.

## Producers

A producer's output is its current state, updated whenever that state changes.

- Freehand Command is the box text.
- Branch Selector is the highlighted row.
- Issue Selector is the selected ticket.

There is no commit step. Freehand's Ctrl+Enter, its `committed` / `edited` lamp, and a PROMPT value distinct from the box all go away. `PROMPT` saves the box text.

A producer states what its value means through its keys. A consumer does not parse meaning out of a raw string. Branch Selector supplies `{"ref": "main"}`. Issue Selector supplies `{"issue": "123"}`, not `"#123"`.

## Consumers

**Supply.** A seated cable counts as supplied. The face never says `missing` for a connected pin. It says `unplugged` for an unconnected required pin, and `empty` for a connected pin whose value is `{}` or lacks a required key. Supply is `CableGraph.connected`. Emptiness is the dict from `read`.

**Reads.** A consumer reads its inputs when it needs them: on a WHEN, or every frame for painting. Painting is display, not transmission.

## WHEN

WHEN has no payload. It means "act now".

`emit()` stays synchronous. A chain such as Pulse → Work Stage → Task Stage runs in one call stack, so the reader downstream sees the value written just before the emit, with no frame lag.

Every graph with a dispatcher wires a Pulse (or another WHEN source) into its WHEN inputs, so the graph shows how work arrives. `AGENTS.md` already requires that of an orchestrator.

`emit` may still store a fading magnitude so `paint_links` can brighten the cable. That magnitude is paint. It is not a payload, and it does not go through `cable_value.check`.

## Identity for actions that cost money

A WHEN has no payload and a DATA value is current state, so two WHENs over the same value look the same. Anything that spends money or writes outside SamDesk acts at most once per identity.

- When Work Stage acts on a WHEN, it mints an `order_id` into the work-order dictionary. `dispatch_work` already mints one when the mapping lacks it.
- Work Stage mints a new order only when its merged inputs differ from the last order it sent (the existing `_published` check). A polling Pulse over unchanged inputs does not re-dispatch.
- Task Stage and the factories act once per `order_id`.

## WORK_ORDER

A work order is the merge of Work Stage's input dictionaries, plus `order_id`, `title` (when the command does not supply one), and `auto_pr`. It is already a flat string hash on Redis (`stringify_work` → `HSET` in `samdesk_contracts/wire/work.py`). Under this rule the cable value and that hash are the same mapping.

| Pin | Example value |
|---|---|
| REPO | `{"repo_url": "https://github.com/owner/repo"}` |
| TARGET (branch) | `{"ref": "main"}` |
| TARGET (issue) | `{"issue": "123"}` |
| COMMAND | `{"instructions": "…", "title": "…"}` |

**Collision.** When two inputs supply the same key, Work Stage refuses to dispatch and names the key on the face. Nothing wins silently.

**Logic lives on the producer, or on Task Stage.** Work Stage does not parse `#123` out of TARGET. When the merged order carries `issue`, Task Stage's `assemble_package` prefixes the instructions with `Act on #N`.

Routing is unchanged. Task Stage and the factories run in other processes, so a work order still crosses over through `HSET` + `PUBLISH`. The hash equals the cable value, so there is nothing to translate. `dispatch_work` still stamps `input_id` on the hash (the member the PUBLISH is addressed to) and still mints `order_id` when the mapping lacks one. Those two fields are routing. Producers write `repo_url` and `issue`. `dispatch_work` still copies `repo` to `repo_url` and `ticket` to `issue` when the target key is absent, so an older hash still routes.

## Kinds that change

| Kind | Value |
|---|---|
| repo, target, command, model, folder | flat dict, held live |
| json (Webhook) | flat dict of `delivery`, `action`, `number`, `title`, `merged`, plus `packet_path` to the full packet on disk. A consumer that must act once per arrival dedupes on `delivery`. |
| signal, gate, color | the same flat dict if anything writes them. No catalog node does. `paint_links` lights a non-empty dict. Magnitude interpolation is retired. `mux_demo.py` still builds the pins. |
| work_order, task, work | the flat dict above; routing stays on Redis |
| when | event, unchanged |

Colors, pin shapes, and kind compatibility stay as `docs/policies/node-style.md` and `samdesk_contracts.chrome` have them. This rule changes the value, not the accent.

## Contract

`source/contracts/samdesk_contracts/cable_value.py`:

- `encode(value: Mapping[str, str]) -> str`
- `decode(text: str) -> dict[str, str]`
- `check(value) -> dict[str, str]` — raises when the value is not an object, when a key or a value is not a string, or when a value is nested
- `merge(*values) -> dict[str, str]` — raises `CableCollision(key)` when a key repeats

`CableCollision` carries the repeated key on `key`.

`CableGraph.write` validates with `check`. A bad value is refused and logged against the producer node. It is not stored. `read` returns the stored dict. Worker threads read a snapshot of those dicts, published the same way `_inputs_snapshot` is published for addressed inputs. `paint_links` treats a DATA cable as lit when the dict is non-empty.

JSON is an ordinary DATA cable. `deliver_json` writes the flat dict. `deliver` and `bind_json` are gone.

## Where it lives

- `samdesk_contracts.cable_value` checks, encodes, decodes, and merges.
- `CableGraph.write` / `read` in `source/canvas/samdesk_canvas/board/cables.py`. A worker reads `_values_snapshot` and `_seated_snapshot`.
- `samdesk_ui.cables` holds and reads the dicts: `broadcast_repo`, `broadcast_target`, `broadcast_issue`, `broadcast_command`, `cable_field`.
- Work Stage merges on WHEN (`source/nodes/WorkOrderStage/`). Freehand Command, Branch Selector, Issue Selector, GH Access, Cursor Skill, Model, and Folder hold their dicts live.
- Task Stage reads `model` and prefixes `Act on #N` in `assemble_package`. Merge Resolver and Issue Builder read `ref` / `issue` and `repo_url`.
- Webhook and PR Number use the flat JSON dict (`samdesk_contracts.json_cable.cable_value`).
- Saved graphs under `graphs/` that had an open Task Stage or Issue Selector WHEN input now have a Pulse with `TIMER_ON` `0` cabled into it. Older cable kinds (`whatwhy`, `where`, `gh`, `wildcard`) still reseat on load.

`docs/humans/` still describes the older interrogative cables. Those files were not edited. `docs/robots/ROBOTS.md` was not edited.

## Acceptance

The rule is in place when all of these are true:

- Every non-WHEN cable value passes `cable_value.check` and round-trips through JSON and a Redis hash.
- A seated cable never shows `missing`. Typing in Freehand Command never dispatches.
- One WHEN over unchanged inputs dispatches at most once. A WHEN after an input changes dispatches one new `order_id`.
- A key collision across Work Stage inputs blocks dispatch and names the key.
- `docs/policies/node-style.md`, `source/contracts/README.md`, and each touched node's README and API describe this rule.
