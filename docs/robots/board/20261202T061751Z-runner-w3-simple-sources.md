# Runners W3: model/view split, simple sources

## Issue

#498, the first of the six wave 3 migrations of the graph runners project (#492): Pulse, Model, Folder, FreehandCommand, PRNumber, Webhook get a `NodeModel` (no Dear PyGui) and their Dear PyGui half becomes a view. It also sets the pattern the other five W3 issues copy (#499 GitHub sources, #500 boards, #501 stages and router, #502 factories, #503 IssueBuilder / VisionBoard), and fixes the W2 open point that loading a model imported Dear PyGui.

## Change

**The adapter: `source/ui/samdesk_ui/hosted_model.py`** (no Dear PyGui, contracts and `samdesk_ui.cables` only).

- `HostedModel(model_cls, *, tag_prefix, parameters, render, frame, redis_factory)`: builds the member's model on a `CanvasPort` (the `ModelPort` on today's `GraphBus`). `call(name, args)`, `state()`, `parameters()`, `set_parameters()`, `poke(fn)`, `attach(apply_zoom=, zoomable=)` (frame hook, `bind_when` / `bind_json` for WHEN and JSON inputs, then `start()`; returns the close callable), `evaluate(dt)`, `close()`, `error`. `call_later` timers run on the frame clock (sum of `dt`) at their own due times; `submit` goes through `samdesk_contracts.offload`; value inputs are polled each frame and handed to `on_value` on change (`None` on a cut); value outputs are re-written each frame. `render(state)` runs once after the outermost call into the model returns and at frame end.
- `ModelView`: the view base. Subclass sets `model_class`; `build_ui` sets `self._root_tag`, registers `_LIVE`, ends with `dpg.set_item_user_data(parent, self.attach())`; override `render(state)`, `frame(dt)`, `shutdown()`; input goes through `self.request(action, **args)` (positional-only `action`, so an action argument may be called `name`).
- `address_sink` is not served by `HostedModel` yet (no migrated node needs it); #501 adds the `WORK:<member_id>` subscription.

**Per node**: `<node>_model.py` (model), `<node>_app.py` (view on `ModelView`; public `_app` functions unchanged, forwarding to the view), `<node>_node.py` (adds `get_model_spec`, imports the view lazily via `importlib.import_module` in `get_fe_spec`, module `__getattr__` for old view names, `preview_fixtures` forwarder where the view has one), `pyproject.toml` `py-modules` gains `<node>_model`.

| Node | Model state | Inputs (private) | Notes |
|------|-------------|------------------|-------|
| Pulse | `timer_on`, `seconds`, `pulses` | `set_timer(on, seconds)` | Timer is `ctx.port.call_later`, re-armed after each pulse. Parameters normalized (`TIMER_ON` "1"/"0", `TIMER_SEC` clamped float string). View flashes when `pulses` changes; it polls the two widgets each frame because tests `set_value` them with no callback |
| Model | `depth`, `short_list`, `chosen`, `catalog` | `set_depth(depth)` | Catalog via `submit(load_catalog)`. `MAX_DEPTH` / `SHORT_LIST` / `CHOSEN` kept in `self._parameters`. Search filter is view-local (`matching_models`) |
| Folder | `folder`, `items`, `lamp` (`granted` / `missing` / `none`), `grants` | none | Grants read once in `__init__` |
| FreehandCommand | `committed`, `commits` | none | The text being typed is view-local; Ctrl+Enter sends `INSERT_PROMPT`. `commits` tells the view to redraw the box even when the text is the same |
| PRNumber | `number`, `delivery`, `arrivals` | none | `on_value("json", packet)`; a cut leaves the number |
| Webhook | `action`, `line`, `lit`, `latest`, `offset`, `primed` | none | Watches the delivery log: `read_appended` on a worker every `POLL_SEC` (0.25 s), first look primes without replay, each new packet `emit_json`. `restore` keeps the offset, so a runner restart delivers what landed meanwhile |

**Docs**: `runner.md` status line; recipe step 4 rewritten (lazy view in the entry module), steps 6 (view) and 7 (tests) added; new section "Hosting a model in the canvas until the cutover" (port table, `HostedModel` / `ModelView` API, view-local state, the W4 swap, compatibility shims, double hosting). `samdesk_ui/__init__.py` docstring names the module.

## Decisions

- The adapter lives in `samdesk_ui` (nodes may import it; it may not import `samdesk_runtime`), so it implements the port itself instead of reusing `HeadlessBus`. Same semantics where the canvas allows; differences: value inputs are polled per frame (the canvas has no push), timers use the frame clock.
- Views keep the names older tests reach into (`ModelNode._chosen`, `_catalog` setter, `_stop` / `_thread`, `FolderNode._root_tag` set after construction) as properties over `state()` / `poke`, never as copies. No existing test was edited.
- Webhook no longer writes the primed (not delivered) packet onto its JSON pin as a value; the face still shows it. Only `connected_json` could read that, and no node calls it. A cable from Webhook now lights only after a real delivery.
- Webhook reads the log every 0.25 s on a worker instead of every frame on the frame thread.
- Model's search text is view state (a presentation filter); everything an MCP read or a reload needs is model state.

## Tests

Windows host, repo `.venv`, throwaway Redis on 6391 (stopped after):

- New `tests/test_simple_source_models.py` (24, headless on `ModelHost`): `check_model_class` for all six; model pins/actions equal the view's declarations; loading the six model specs in a subprocess with only contracts on `PYTHONPATH` imports no `dearpygui`, `samdesk_ui`, `samdesk_canvas`, `samdesk_engine` or `*_app`; the runner's `ModelCatalog` finds them; Pulse hand / WHEN / scheduler timer / clamping / reload; Model queue, depth, parameters, catalog on a worker kept across reload; Folder grants, lamp, bad name; FreehandCommand commit and design parameters; PRNumber packets; Webhook → PRNumber through the delivery log including a reload that keeps the offset.
- New `tests/test_hosted_model.py` (9, headless, fake `GraphBus`): attach / bind / start / close; render once per outer call and error propagation; inputs like the headless bus; frame-clock timers (Pulse fires twice in one long frame); `tick_hz`; outputs rewritten after a reset; a view built before the board; worker callbacks on drain and dropped after close; `ModelView` round trip.
- See the PR body for the full command list and counts.

## Open

- **Double hosting.** A graph in `graphs/RUNNING` also runs in its runner, so a migrated node runs twice until the cutover. Harmless for these six (no outside effects). Boards (#500) and factories (#502) dispatch WORK / launch agents: they must decide how the canvas copy and the runner copy avoid acting twice.
- `HostedModel` does not serve `address_sink`; #501 adds it.
- Offloaded results reach a hosted model only when something drains `offload` (the Engine each frame, `frame_pump` in bare contexts). A bare Dear PyGui test with neither never sees worker results (as before: the old Model thread's queue was drained in `evaluate`).
- Entry modules of the 12 unmigrated nodes still import their `_app` at module level; each migration fixes its own.
