Status (2026-11-13): fixed on dev (commit 75dc2fa). `Engine` sets `manual_callback_management=True` and `Engine.run_callbacks()` drains `dpg.get_callback_queue()` at the top of each `step()`, before `on_frame`. `CableGraph.tick` publishes `_inputs_snapshot`, and `addressed_inputs` called off the frame thread (WorkStage / Switch listeners) reads that copy, with no dpg call and no `_forget_link`. `paint_links` iterates a copy. Tests: `tests/test_engine.py::test_dear_pygui_callbacks_run_inside_step_on_the_frame_thread`, `tests/test_offload.py`. Paths below predate the package move (`source/canvas/engine/` is now `source/canvas/samdesk_canvas/board/`).

# Dear PyGui callbacks run on a second thread and race the frame loop

Found 2026-11-13 in a read-only sweep. Deferred to the structural refactor:
the fix changes how the whole engine drives a frame, not one call site.

## What goes wrong

Dear PyGui runs widget and handler callbacks on its own callback thread unless
the app opts out. `Engine` never opts out. `dpg.configure_app` is called once,
for anti-aliasing (`source/engine/samdesk_engine/engine.py:248`), and nothing
in `source/` sets `manual_callback_management` or calls `dpg.run_callbacks`.
So every callback below runs concurrently with `Engine.step`
(`engine.py:280-309`: `pubsub.drain`, `frame_pump.tick`, every panel's
`on_frame`, `render_dearpygui_frame`).

Callbacks that mutate state the frame thread is reading:

- `DisplayEngine.on_wheel` -> `zoom_by` writes `self.pan` / `self.zoom` and
  walks `self.model.members` (`source/canvas/engine/display_engine.py:916`,
  `949-963`). The frame thread reads `zoom` / `pan` in
  `_sync_member_world_position` (`~1019-1048`) and writes `member.position`
  there (`1040-1041`).
- `DisplayEngine.on_key_press` -> `delete_selected` calls
  `model.delete_node`, `destroy_hosted_node`, `dpg.delete_item`, and
  `cables.forget_node` (`display_engine.py:225-283`, `286`). The frame thread's
  `sync_members` (`576`, called from `source/canvas/panels/canvas.py:103`)
  iterates `model.members` (copied with `list(...)`) and then calls into items
  that may have just been deleted.
- `on_link` / `on_delink` / `on_graph_drop` are the node editor's
  `callback`, `delink_callback`, and `drop_callback`
  (`source/canvas/panels/canvas.py:83-89`). They write `CableGraph.links`,
  `incoming`, and `outgoing` (`source/canvas/engine/cables.py:330-437`).
  `CableGraph.paint_links` iterates `self.links.values()` directly, without a
  copy, once per frame (`cables.py:566-569`, called from `tick` at `548`).
- `Engine._on_key`, `_on_pointer_move`, `_on_wheel` are registered on a
  `handler_registry` (`engine.py:252-255`; bodies at `634-660`) and fan out to
  every panel on the callback thread.

Worker threads have the same problem from the other side. The WorkStage and
Switch listener threads call `connected_addressed_inputs`
(`source/nodes/WorkStage/work_stage_app.py:230-259`,
`source/nodes/Switch/switch_app.py:468-498`;
`source/contracts/samdesk_contracts/cables.py:416-430`), which lands in
`CableGraph.addressed_inputs` (`cables.py:188-211`). That method calls
`dpg.does_item_exist` and `dpg.get_item_user_data` and, for a vanished widget,
`_forget_link`, which pops from `links` / `incoming` / `outgoing` and deletes a
theme. All of it runs on a Redis listener thread, so a third thread mutates
the same dicts.

## Trigger

- Zoom with the wheel while a cable is being painted: `paint_links` can raise
  `RuntimeError: dictionary changed size during iteration` if `on_link` /
  `on_delink` lands mid-iteration. Same with a cable drag-drop.
- Press Delete on a selected node while the frame is inside `sync_members` or
  `paint_links`.
- A WORK order arrives at a Switch or WorkStage while the user is cutting a
  cable: the listener thread sees a half-updated `links` / `outgoing` pair, or
  `_forget_link`s an item the callback thread is already removing.

Most of these are narrow windows, which is why they look like rare "zoom
failed" notes and dropped orders rather than a crash. `on_wheel` catches
everything and posts `error — zoom failed` (`display_engine.py:916-922`), and
the WorkStage and Switch listener threads end in `except Exception: return`,
so a race on those paths leaves no trace at all.

## Why tests do not see it

The harness drives frames with `engine.step()` and fires callbacks inline on
the test thread (`source/contracts/samdesk_contracts/testing/driver.py:201-205`
calls `board.on_key_press` directly; `tests/test_selection.py` calls
`on_link` and `select_in_rect` directly). Nothing in the suite has a second
thread, so a race cannot reproduce.

## Impact

Intermittent: lost or duplicated cable edits, a missed zoom notch, a node
that disappears from the model but not the canvas (or the reverse), and a
Switch or WorkStage that routes an order to an input that was just cut. All of
it is hard to reproduce and leaves no log line.

## Direction for the refactor

- `dpg.configure_app(manual_callback_management=True)`, and each `step()` drain
  `dpg.get_callback_queue()` into `dpg.run_callbacks(...)` before the panels'
  `on_frame`. Every callback then runs on the frame thread, in order.
- Note the other half of that switch: with manual management DPG frame
  callbacks are queued too, so the self-armed `frame_pump` path used by node
  previews (`frame_pump` docs in `docs/robots/ROBOTS.md`) needs its own drain.
- Give worker threads a read-only per-frame snapshot instead of the live bus.
  For example, `CableGraph` publishes an immutable `{src_pin: [inputs]}` copy at
  the end of `tick`, and `connected_addressed_inputs` reads that. No dpg call
  and no `_forget_link` from a worker.
- Add a test that fires a callback from a second thread while stepping, or at
  least asserts `Engine` set `manual_callback_management` and that the harness
  runs callbacks through the same queue the engine does.

Related: [blocking_io_on_the_ui_thread.md](blocking_io_on_the_ui_thread.md).
