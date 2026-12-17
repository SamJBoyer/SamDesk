# Runners W3: model/view split for the GitHub sources

## Issue

#499, wave 3 of the graph runners project (#492): GhAccessNode and CursorSkill get node models, following the pattern #498 set (`samdesk_ui.hosted_model`, "Recipe" and "Hosting a model in the canvas until the cutover" in `source/contracts/redis/runner.md`).

## Change

Each node gets `<node>_model.py` (a `NodeModel`, no Dear PyGui, no `samdesk_ui`). The entry module gets `get_model_spec()` and loads the view lazily (`importlib`, a module `__getattr__` for the old view names, a `preview_fixtures` forwarder). `<node>_model` is in `py-modules`. `ACTIONS`, `PINS`, `API.md` and `test_action_parity` are unchanged.

- **GhAccessNode** (`gh_access_model.GhAccessModel`): the URL, the branch, the branch list, the lamp status (`idle` / `checking` / `reachable` / `unreachable`) and the last error are state. `GIT_URL` and `BRANCH` are the parameters, kept in step with what is shown. The poll is a timer plus a worker: `call_later` runs `_check`, which submits one job (`check_repo`, then `list_branches` when the repo answered, each conditional on its ETag); `_checked` applies the answer on the loop and re-arms the timer from the budget fields (`poll_wait_sec`, unchanged arithmetic). Outputs `repo` and `target` are values. The public `set_gh_url` and `get_remote_status` and the view input `set_branch` are model methods.
- **CursorSkill** (`cursor_skill_model.CursorSkillModel`): `load_skills` and its helpers (`SkillSnapshot`, `command_for`, the walk, the budget) moved over unchanged. REPO and TARGET arrive through `on_value` (and are read on `start`); a change clears the list and re-lists. State: url, ref, skill list, chosen skill, status (`idle` / `listing` / `connected` / `error` / `rate limited`), error. `LIST_SKILLS` and `SELECT_SKILL` are model methods; `SKILL` is the parameter. The `command` output is a value.
- **Views** (`gh_access_app`, `cursor_skill_app`) are `ModelView`s: `render(state)` paints the lamp, the dropdown(s) and the URL field; Enter in the URL field sends `set_gh_url`, a dropdown pick sends `set_branch` / `SELECT_SKILL` through `request()`. The pulsing "checking" lamp is view-only. The public `_app` functions (`set_gh_url`, `get_remote_status`, `list_skills`, `select_skill`, `read_parameters`) forward to the view. Pure helpers old tests import (`poll_wait_sec`, `load_skills`, `command_for`, constants) are re-exported from `_app`.

## Decisions

- **Poll as timer + worker, one read at a time.** The old nodes ran a thread that slept in 0.25 s slices and woke on a URL change. The model has one `_inflight` read; a URL (or target) change during a read sets `_recheck`, the stale answer is dropped by comparing the URL (and ref) it was fetched for, and the next read starts at once. Re-entering the same URL still clears the ETags and re-checks, as before. A blank URL polls nothing (the old thread looped every 3 s doing nothing).
- **Unsupported URL** stays `unreachable` with the error `Unsupported GitHub URL` and re-checks on the short interval (it costs no GitHub call), as before. A worker exception is `unreachable` / `error` with a 60 s backoff (before, it killed the poll thread in GhAccessNode).
- **Log lines** use `log_fe_error(..., instance=member_id)`; in the canvas the member id is the node's, as before.
- **The URL field is applied on Enter only.** The old view also re-read the field every frame and broadcast what was typed, with no ETag reset. A field edit now reaches the model only through its callback (Enter), as the tooltip says. A URL typed but not entered is not in the saved graph.
- **`on_parameters`** applies a `GIT_URL` / `BRANCH` / `SKILL` change from a design command, so a runner honours `set_parameters` on these nodes.
- **Both nodes only read GitHub**, so the "double hosting" note in runner.md applies with one caveat: a graph in the running set polls twice (canvas and runner) against one shared GitHub budget until the wave 5 cutover. The ETag path keeps it cheap (304s do not spend budget).
- **No gap in `HostedModel`** needed a change.

## Tests

- New `tests/test_github_source_models.py` (30): `MODELS` table with `check_model_class`, pins/actions parity with the view, the no-Dear-PyGui spec-load subprocess, the runner catalog lookup, and logic on a `ModelHost` with `fake_gh`: branch list and outputs, saved branch dropped, idle polls nothing, URL change resets and follows the lamp, bad calls, design-command URL, If-None-Match, rate limit does not re-poll, stale answer dropped on a URL change, unsupported URL, worker failure, stop cancels the poll, restore; CursorSkill listing at a ref, relist on target change, a gone choice dropped, default branch, error, rate limit keeps the list, cut cable, stop.
- `tests/conftest.py::fast_polling` patches `gh_access_model.POLL_INTERVAL_SEC` (the interval is read in the model now).
- `tests/test_git_poll.py` keeps the wait arithmetic tests; its thread tests (`_start_services`, `_ui_queue`, monkeypatching `gh_access_app.check_repo`) tested the removed internals and live on as the model tests above.
- Unedited and passing: `test_gh_access_node`, `test_cursor_skill`, `test_git_preview`, `test_pulse_node`, `test_branch_selector`, `test_issue_selector_sequence`, `test_issue_builder`, `test_composed_chains`, `test_legacy_aliases`, `test_fe_log`, `test_cables`, `test_canvas_lockin`, `test_graph_model`.

Windows host, repo `.venv`, throwaway Redis on 6392: see the PR for counts. Failures seen are the known Windows ones (`test_selection` x2, `test_modules` make-module, MergeResolver zoom-2.0 layout) and `test_mcp_*` (`anyio` is not installed in this venv).

## Open

- The `test_git_preview` shim: the GhAccessNode view keeps `_ui_queue` / `_drain_ui_queue` / `_lamp_locked` only because that unedited test pokes them; nothing in the model feeds them.
- Wave 4 should check that a view bound to a runner still gets `status` and `branches` fast enough for the dropdown (`render` is the only reader).
