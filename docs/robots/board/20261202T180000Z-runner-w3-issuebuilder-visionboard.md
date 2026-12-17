# Runners W3: model/view split for IssueBuilder and VisionBoard

## Issue

#503, wave 3 of the graph runners project (#492): IssueBuilder gets a node model following the pattern of #498-#502; VisionBoard (`native_graph`) is decided and documented.

## Change

- **IssueBuilder** (`issue_builder_model.IssueBuilderModel`, a `CanvasCopy`, no Dear PyGui). Model: the draft, the model picker, pasted photos, the filing flow, the retry (`PENDING` / `SETTLED`, kept in step with `DRAFT` so Capture saves them) and the lamp with its tooltip. Pure helpers (`_parse_issue`, `_next_request`, `_request_to_send`, `_define_issue`, `_file_request`, `_attach_pictures`, photo sniffing) moved there and are re-exported from `issue_builder_app`. `FILE_ISSUE` is one `ctx.port.submit` job; the result settles the lamp on the loop. The view (`issue_builder_app.IssueBuilder`, a `ModelView`) keeps the chat box, dropdown, lamp, word wrap and clipboard read, and sends the view inputs `set_draft(text, rewrap?)`, `set_model`, `add_photo` (base64) and the public `FILE_ISSUE` on Ctrl+Enter. `ACTIONS`, `API.md` and `test_action_parity` are unchanged. The entry module has `get_model_spec` and loads the view lazily; `issue_builder_model` is in `py-modules`. Added a package README.
- **VisionBoard: no model, view only.** No pins, no actions, no running logic; `NOTES` / `CONTAINERS` are graph parameters that a design command sets, which is what a runner already keeps for a `no_model` member. A model would send every drag step through a Redis action and then copy state into parameters anyway. Camera, drag and editor stay view-local. Wave 4 sends `set_parameters` at the commit points. The entry module now loads its view lazily so a runner that imports it to look for `get_model_spec` does not load Dear PyGui. Documented in `runner.md` ("IssueBuilder and VisionBoard") and a new `README.md`.

## Decisions

- **Passive copy blocks the canvas press.** Following the rule as the issue asks, `FILE_ISSUE` on the canvas copy files nothing while the graph is in `RUNNER:GRAPHS` (tip: `view only · runner <graph> runs this node`; nothing is settled). IssueBuilder has no automatic trigger, so double firing was not the risk; the cost is that until wave 4 a graph in the running set cannot file from the canvas, because the runner's copy holds the draft from the graph file, not what is typed.
- **Interrupted filing.** A restore that finds `lamp = working` (a runner died mid-filing) comes back `bad` / `interrupted` with the request pending; the issue may already be open, so nothing retries by itself.
- **Photos are model memory, not state** (`photos` in state is a count). `add_photo` takes base64; wave 4 may prefer an upload key for large images.
- **Error key.** `log_fe_error` / `clear_fe_error` use `samdesk::<member_id>` (the hosted tag) so MCP `read_node` still reports `unplugged`. The other migrated models pass the bare member id, which `last_fe_error(tag)` does not match; not changed here.
- **Settling reads the model's draft.** The old node read the widget at completion; the view now forwards the chat each frame and before a press, so the two agree.

## Tests

New `tests/test_issue_builder_model.py` (23): `MODELS` table with `check_model_class`, parity with the actions module, the no-Dear-PyGui subprocess (also loads the VisionBoard entry module and asserts it has no model), the runner catalog (IssueBuilder found, VisionBoard `no_model`), VisionBoard parameter round trip, and logic on a `ModelHost` with canned model and GitHub answers (filing, model choice, unplugged, no token, retry, worker crash, edit after result, reflow, capture round trip, design command, interrupted restore, photos, stop, passive copy, runner copy). A fake `cursor_sdk` covers `_define_issue`; nothing calls a real model or GitHub.

Existing canvas tests pass unedited (Linux, Xvfb, throwaway Redis): `test_issue_builder`, `test_vision_board`, `test_gh_access_node`, `test_fe_log`, `test_node_layout`, `test_preview`, `test_mcp_nodes`, `test_legacy_aliases`, `test_canvas_lockin`.

## Open

- Wave 4 must route `set_draft` / `FILE_ISSUE` to the runner for a viewed running graph, or the canvas copy stays passive there.
- VisionBoard's commit points need design commands in wave 4.
