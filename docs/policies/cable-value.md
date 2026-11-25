# Cable values

Every cable carries a flat JSON dictionary of strings, except WHEN, which is a payload-less event. A producer holds its current value. A consumer reads that value when a WHEN fires, or when it paints its face. Nothing commits a value onto a cable.

This replaces the commit-on-keystroke / commit-on-click bus. That bus is why a seated TARGET or COMMAND cable shows `missing` until the supplier is triggered (#487).

This file is the rule. The code still behaves as [Code today](#code-today). The [tickets](#tickets) land the rule. A change that follows this file belongs in the ticket that names it.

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

**Logic moves to producers.** `build_contract` stops parsing `#123` out of TARGET. The `Act on #123` prefix becomes the issue producer's job, or Task Stage's when it sees `issue`.

Routing is unchanged. Task Stage and the factories run in other processes, so a work order still crosses over through `HSET` + `PUBLISH`. The hash equals the cable value, so there is nothing to translate. `dispatch_work` still stamps `input_id` on the hash (the member the PUBLISH is addressed to) and still mints `order_id` when the mapping lacks one. Those two fields are routing. The aliases `repo` → `repo_url` and `ticket` → `issue` inside `dispatch_work` go away once producers write the keys above.

## Kinds that change

| Kind | Today | Under this rule |
|---|---|---|
| repo, target, command, model, folder | bare string, written on commit | flat dict, held live |
| json (Webhook) | nested GitHub packet, delivered per `delivery` id via `bind_json` | flat dict of the fields used (`delivery`, `action`, `number`, `title`, `merged`), plus `packet_path` to the full packet on disk. A consumer that must act once per arrival dedupes on `delivery`, not on the value. |
| signal, gate, color | float / tuple | strings (`"0.42"`, `"true"`, `"#rrggbb"`), or removed if nothing real uses them. The engine ticket decides. No catalog node writes these kinds. `paint_links` still paints them, and `source/canvas/samdesk_canvas/testing/mux_demo.py` still builds them. |
| work_order, task, work | addressing; Redis routing | value is the flat dict above; routing stays on Redis |
| when | event | event, unchanged |

Colors, pin shapes, and kind compatibility stay as `docs/policies/node-style.md` and `samdesk_contracts.chrome` have them. This rule changes the value, not the accent.

## Contract

The engine ticket adds `source/contracts/samdesk_contracts/cable_value.py`:

- `encode(value: Mapping[str, str]) -> str`
- `decode(text: str) -> dict[str, str]`
- `check(value) -> dict[str, str]` — raises when the value is not an object, when a key or a value is not a string, or when a value is nested
- `merge(*values) -> dict[str, str]` — raises `CableCollision(key)` when a key repeats

`CableCollision` carries the repeated key on `key`.

`CableGraph.write` validates with `check`. A bad value is refused and logged against the producer node. It is not stored. `read` returns the stored dict. Worker threads read a snapshot of those dicts, published the same way `_inputs_snapshot` is published for addressed inputs. `paint_links` treats a DATA cable as lit when the dict is non-empty.

`deliver` and `bind_json` go away in the engine ticket. JSON becomes an ordinary DATA cable. The Webhook ticket is what writes the flat dict. Retiring `deliver` in the engine ticket leaves Webhook's call site to update in the same change, or the Webhook ticket lands first. The engine ticket states which.

## Code today

Verified against the tree this policy was written from. Tickets start here.

- `CableGraph.write` stores whatever it is given. `read` returns the latest value on the output seated on that input (`source/canvas/samdesk_canvas/board/cables.py`).
- Work Stage has no WHEN pin. `evaluate` calls `_consider` every frame (`source/nodes/WorkOrderStage/work_order_stage_app.py`). `_consider` calls `dispatch_to_connected_inputs` when the repo, target, and command strings are non-empty and differ from `_published`. A value change is the trigger. That is why a live box would dispatch on every keystroke.
- `missing_names` treats a blank string as missing. `face_label` draws `missing` (`WORD_MISSING`) for a blank read. `connected_repo`, `connected_target`, and `connected_command` (`samdesk_ui/cables.py`) return `None` when the pin is unconnected and `""` when it is seated and the output was never written, or was written as `""`. The face cannot tell those apart. Under this rule, `connected` is supply and the dict is emptiness.
- `broadcast_repo`, `broadcast_target`, and `broadcast_command` write a bare string.
- Freehand Command writes on Ctrl+Enter, on `INSERT_PROMPT`, and on load (`broadcast_command` of `_committed`). Typing stays in the box. The lamp says `committed` or `edited`. `PROMPT` saves `_committed`, not the uncommitted box (`source/nodes/FreehandCommand/`).
- Branch Selector writes TARGET inside `send_tickets` (`broadcast_target`). Issue Selector writes `"#{id}"` on TARGET and the issue text on COMMAND, on send. GH Access writes the URL and the branch through the same helpers.
- `dispatch_work` (`samdesk_contracts/wire/work.py`) runs `stringify_work`, mints `order_id` when absent, stamps `input_id`, copies `repo` to `repo_url` and `ticket` to `issue` when the target key is absent, then `HSET`s `WORK:<order_id>` and `PUBLISH`es that key on `WORK:<input_id>`.
- `stringify_work` keeps unknown keys. It coerces `auto_pr` (`_BOOL_KEYS`), `pictures` (`_PICTURE_KEYS`), `instructions` (`_TEXT_KEYS`), and `None` to `""`.
- JSON: `CableGraph.deliver` stores `{event, delivery, body}` and calls each `bind_json` handler with its own copy. A packet with no `delivery` is dropped. Webhook calls `deliver_json`. The packet shape lives in `samdesk_contracts/json_cable.py`.
- WHEN: `emit` sets the output to `1.0`, then calls each bound handler on the same stack. Re-entry on that output is ignored. `_decay_pulses` fades `*.when.out` for paint.
- Off the frame thread, `addressed_inputs` reads `_inputs_snapshot`. Pin values have no such snapshot. A one-frame lag drops a WORK order; the comment on `_inputs_snapshot` says why.
- `paint_links` lights `repo`, `target`, `command`, `model`, and `folder` when `str(value).strip()` is non-empty, `json` when `delivery` is non-empty, and `signal` / `gate` / `when` by magnitude. `work`, `work_order`, and `task` stay full `WORK`.

`docs/humans/` still describes the older interrogative cables. Those files were not edited. `docs/robots/ROBOTS.md` was not edited.

## Tickets

Each of these is its own change. This policy does not implement them.

1. **Engine and contract.** Add `cable_value.py`. Make `CableGraph.write` / `read` validate and return dicts. Snapshot values for worker threads, same pattern as `_inputs_snapshot`. Make `paint_links` lit/unlit read "non-empty dict", and update the brightness table in `docs/policies/node-style.md` to match. Retire `deliver` / `bind_json`, coordinated with ticket 5. Decide `signal`, `gate`, and `color`.
2. **Work Stage, Freehand Command, and Branch Selector.** Closes #487. Work Stage gets a WHEN input and the supplied / empty / unplugged face. It merges and refuses on a collision. Freehand Command drops the commit. Branch Selector supplies the highlighted row as `{"ref": …}`. Update each node's README and API.
3. **Remaining producers.** Issue Selector, GH Access, Cursor Skill, Model, and Folder. Update each README and API.
4. **Remaining consumers.** Task Stage, Merge Resolver, Issue Builder, and Cursor Skill. Update each README and API.
5. **Webhook.** Flatten the JSON cable. Update the Webhook README and API, and PR Number's README if it still describes a nested packet.
6. **Saved graphs.** Update any saved graph that relied on commit semantics, and wire a Pulse into each dispatcher's WHEN input. Shipped files under `graphs/` still store older kinds (`whatwhy`, `where`, `gh`, `wildcard`). Load already reseats those (`CableGraph._SEAT_ON` and `graph_model`). Ticket 6 does not re-seat them. `graphs/samdesk.json` already has Branch Selector and Pulse members.

## Acceptance

The tickets are done when all of these are true:

- Every non-WHEN cable value passes `cable_value.check` and round-trips through JSON and a Redis hash.
- A seated cable never shows `missing`. Typing in Freehand Command never dispatches.
- One WHEN over unchanged inputs dispatches at most once. A WHEN after an input changes dispatches one new `order_id`.
- A key collision across Work Stage inputs blocks dispatch and names the key.
- `docs/policies/node-style.md`, `source/contracts/README.md`, and each touched node's README and API describe this rule.
