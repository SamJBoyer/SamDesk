# Integration testing

SamDesk's breakage is usually at a seam between two modules: a Redis field
renamed on one side, a consumer group that never acks, a widget callback that
stops firing. Unit tests on either side of that seam pass while the seam is
broken. The suite in [`tests/`](../tests/) boots the real canvas, presses the
real widgets, and asserts the real payloads.

Related: [`Docs/node_protocol.md`](node_protocol.md),
[`SamDesk-Contracts/redis/README.md`](../SamDesk-Contracts/redis/README.md).

The harness lives in
[`SamDesk-Contracts/samdesk_contracts/testing/`](../SamDesk-Contracts/samdesk_contracts/testing/).
It imports nothing from any node — node-specific pieces (which wire helpers to
build payloads with) are injected by `conftest`. GitHub REST is swapped on
`samdesk_contracts.human_gate.github_request`.

---

## Running

Canvas tests need a display (`DISPLAY`) and Redis, and must not share the live
`samdesk-canvas` compose process (one DPG context per process).
`pytest -m "not canvas"` needs no display.

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt -r requirements-dev.txt
.venv\Scripts\python -m pytest
```

On Linux or macOS the interpreter is `.venv/bin/python`. Canvas tests need
`DISPLAY` and Redis. Run pytest from the repo root.

Redis tests flush `redis://127.0.0.1:6390/0` unless `REDIS_URL` names another
server that is not the compose bus. Roughly 30 seconds.

Windows Cursor terminals inherit `REDIS_URL=redis://127.0.0.1:6379/0` from
`.vscode/settings.json` (`terminal.integrated.env.windows`). That is the live
compose bus. `redis_client` now refuses to FLUSHDB that URL and fences ordinary
pytest to port 6390, but any helper that honors `REDIS_URL` as-is — or a
future fixture that forgets the fence — will hit the operator Redis. Unset
`REDIS_URL` in that terminal, or point it at a throwaway server, before
running pytest. Do not change the settings file without an operator decision.

Selecting subsets:

```bash
pytest tests/test_wire_contract.py   # no GUI, no Redis, no git
pytest tests/test_preview.py         # Selkies aesthetic scorer; no display; needs Pillow
pytest -m "not canvas"               # everything that needs no display
pytest tests/test_nodeflow.py -k t7  # one seam
```

`pytest.ini` sets `testpaths` and declares the `canvas` / `redis`
markers. Never add `pytest-xdist`: one DPG context per process means canvas
tests stay serial.

The suite runs against **this checkout**, not whatever the editable installs
point at: `conftest` puts the repo's source directories at the front of
`sys.path`.

---

## How an agent pilots the GUI

The canvas and every FE run in **one Python process**. Tests drive the same
code a click would — no OS-level input injection, no pixel matching.

| Capability | API |
|---|---|
| Address any widget | `samdesk::{member_id}::{suffix}` via `hosted_node_tag()` |
| Read / write widget state | `dpg.get_value` / `dpg.set_value` |
| Fire the real handler | `dpg.get_item_callback(tag)` then call it |
| Advance time | `dpg.render_dearpygui_frame()` in a controlled loop |
| See the screen | `dpg.output_frame_buffer(path)` |

`show_viewport(minimized=True)` renders nothing. Show the viewport on the
framebuffer origin (Xvfb):

```python
dpg.create_viewport(width=1280, height=800, x_pos=0, y_pos=0)
dpg.setup_dearpygui()
dpg.show_viewport()
```

`frame_pump` is a module-global shared by every FE. Under the SamDesk Engine
it is claimed at boot and ticked exactly once per `Engine.step()`; without an
engine it arms relative to `get_frame_count() + 1`. Call `frame_pump.reset()`
when destroying a DPG context (`Engine.shutdown()` does). Coverage:
[`tests/test_frame_pump.py`](../tests/test_frame_pump.py),
[`tests/test_engine.py`](../tests/test_engine.py), plus
`test_first_node_on_an_empty_board_still_updates` in
[`tests/test_canvas_harness.py`](../tests/test_canvas_harness.py).

Panels talk over local pub/sub (`samdesk_contracts.pubsub`), drained at the
start of each `step()`. A message published during frame N is handled in
frame N+1, so a test pumps before it asserts on the status strip
(`panels.status.STATUS_TAG`) or the Supervisor log. A node_editor selection
reaches the Supervisor's Logs tab in three frames (publish, deliver, ImGui's
one-frame tab switch). Coverage: [`tests/test_pubsub.py`](../tests/test_pubsub.py).

---

## Cloud pipeline under test

WorkDispatcher → CloudFactory → PRManager. Factory pipeline traffic is on
the same Redis database as Supervisor keys (`REDIS_URL`).
PRManager does not read Redis: it lists open PRs GitHub marks mergeable.

The middle of the chain is not testable in a fast loop: `CloudFactoryManager`
talks to Cursor's cloud API. **Cut at the VM boundary.** `FakeCloudFactory`
returns `bc-` ids and a canned PR URL. WorkDispatcher posts a `WORK` hash and
publishes that Redis key on the cabled factory sink. PRManager is fed
mergeable PRs through `FakeGh`, not `CLOUDFINISHED`. Everything on both sides
of that cut stays real.

The real CloudFactory BE is never launched from the dispatcher tests: with no
Supervisor alive, `DisplayEngine._maybe_launch_backend` logs and skips.

WORK hashes keep extra keys. Tests assert the contract names are present — see
[`tests/test_wire_contract.py`](../tests/test_wire_contract.py).

`WORK` contract names: `order_id`, `repo_url`, `issue`, `title`, `model`,
`instructions`, `graphtype`, `graph`, `sink_id`. Optional: `ref`, `pictures`, `auto_pr`.
CloudFactory launch needs `repo_url`, `title`, `instructions`. PRManager shows
and opens mergeable PRs; it does not consume `CLOUDFINISHED`.

CloudRemote is the same cut: `FakeCloudFactory` plus a `CLOUDTARGET` machine
name. With no name, the order stays pending. A machine that already has a
queued or running `REMOTERUN` holds later orders; finishing, erroring, or
aborting that agent launches the next one, and an idle machine in
`CLOUDTARGET` launches it there. Only the oldest order launches, including
when that launch is still retrying and after a restart (`CLOUDQUEUE`). Live
rows are `REMOTERUN`, not `CLOUDRUN`. See
[`tests/test_cloudremote_flow.py`](../tests/test_cloudremote_flow.py).

---

## Harness

```text
SamDesk-Contracts/samdesk_contracts/testing/
  __init__.py           # public surface
  harness.py            # CanvasHarness
  driver.py             # NodeDriver
  fakes.py              # FakeGh, FakeCloudFactory
tests/
  conftest.py
  test_frame_pump.py
  test_engine.py                # dock, slot rules, step / shutdown
  test_pubsub.py                # local pub/sub semantics
  test_canvas_harness.py
  test_git_node.py              # GIT source → cabled GIT sinks
  test_nodeflow.py              # WorkDispatcher → PRManager seams
  test_humangate_flow.py        # AutoIntegrate: conflicting PR → order ref
  test_node_runtime.py
  test_wire_contract.py
  test_cloudfactory_flow.py
```

### `CanvasHarness`

| Method | Behavior |
|---|---|
| `boot()` | `build_canvas(model)` with `GraphModel(path=<tmp>)`, viewport at `(0, 0)`, no Supervisor panel |
| `engine` / `board` | The booted `Engine`; the canvas panel's `DisplayEngine` (`engine.panel("canvas").board`) |
| `drop(node_name, position="auto")` | Catalog drop; returns a `NodeDriver` |
| `pump(n)` | `engine.step()`, n times (drain pub/sub, tick `frame_pump`, panels' `on_frame`, render) |
| `wait_until(pred, timeout=10)` | Pumps until true or raises `HarnessTimeout` with a screenshot |
| `screenshot(name)` | Into the per-test artifacts directory |
| `clear_board()` | Deletes every member, running each FE's cleanup |
| `shutdown()` | `clear_board()`, then `engine.shutdown()` (panels, pub/sub, `frame_pump`, context) |

`wait_until` is required. Every FE in this chain updates through a background
thread → `_ui_queue` → frame-pump drain, so a fixed frame count is a race.
Other panels are reached by id: `harness.engine.panel("files")` is the file
explorer, `"catalog"`, `"status"`, and `"supervisor"` (when booted with
`supervisor_panel=True`).

### `NodeDriver`

```python
from samdesk_contracts.cables import pin_tag

d = harness.drop("work_dispatcher")
git = harness.drop("git")
git.type_into("git_url", "https://github.com/acme/widgets")
harness.board.on_link(
    "graph_editor",
    (pin_tag(git.tag_prefix, "git", "out"), pin_tag(d.tag_prefix, "git", "in")),
)
harness.wait_for_widget(d, f"ticket_btn_{issue_id}")
d.select(f"ticket_model_{issue_id}", "high")
d.click(f"ticket_btn_{issue_id}")
```

`fire` and `click` go through `dpg.get_item_callback`. Callbacks are invoked
with as many of `(sender, app_data, user_data)` as their signature accepts.

### Fixtures

**`FakeGh`** — monkeypatches `github_request` on `samdesk_contracts.human_gate`
for the human gates and PRManager. It answers GitHub REST: repo GET, label
list/create, `GET /issues?labels=…`, issue label add/remove, issue comments,
pull-request body updates, and `GET /pulls`.
Issue lists are filtered by label (`agent-ready` vs whatever the WorkDispatcher dropdown targets).
`add_merge_success` / `add_merge_fail` register open PRs GitHub marks
mergeable or conflicting.

### Redis

`redis_client` flushes `redis://127.0.0.1:6390/0` around every Redis test,
unless `REDIS_URL` names a different server that is not the compose bus.
A plain pytest run does not flush `redis://127.0.0.1:6379/0` or the canvas
container's `redis://redis:6379/0`.

---

## Scenarios

[`tests/test_git_node.py`](../tests/test_git_node.py):

| # | Scenario | Catches |
|---|---|---|
| G1 | Cable GIT out to WorkDispatcher and PRManager. Type a URL on Git. Both sinks show that URL and lock their fields. | GIT source does not fan out |
| G2 | GIT out refuses a WORK in | Kind check inverted |
| G3 | Git lamp goes live on a reachable repo and warns when `check_repo` fails | Status light stuck / swallowed errors |


[`tests/test_nodeflow.py`](../tests/test_nodeflow.py):

| # | Scenario | Catches |
|---|---|---|
| T1 | Cable WORK to CloudFactory. Click a ticket row. Assert a `WORK:<order_id>` hash carries the contract (`repo_url`, `issue`, `title`, `model`, `instructions`, `graphtype`, `sink_id`). The click does not relabel the issue. | Unrouted dispatch / field drops; a click claiming the ticket before the factory accepts it |
| T1b | Empty issue body dispatches with `instructions` = title | Body/title fallback inverted |
| T2 | Row model combo `high` → payload `model` `claude-opus-5` | Per-row widget → payload |
| T2b | GitHub repo GET failing surfaces on `status_text` | Errors swallowed |
| T4 | Seed a mergeable PR, send one poll. Row widgets exist, open-PR / pull / vscode / cursor visible | GitHub list → GUI; frame-pump drain |
| T4p | Cable git and pump with no poll. The board stays Idle, then one poll lists the PR | PRManager fetching on its own |
| T4b | An `agent-ready` issue is never rendered on PRManager | Queue filter inverted |
| T5 | An unscored or conflicting PR is not listed on PRManager | Status filter inverted |
| T5c | An open PR GitHub marks mergeable is listed | `mergeable: true` reaches PRManager |
| T7 | Click dismiss. Row gone, GitHub PR still open, no issue closed | Local hide vs GUI teardown |
| T7b | Dismiss, then `mergeable` null, then mergeable again. Row stays gone | A recalculation clearing dismiss |
| T7c | A merged pull body `Closes #N` closes that one issue. A URL containing another number does not. | Keyword closing on a non-default branch || T9 | Click pull. PR head lands under `PR_SCOPE_ROOT/<repo>/pr-<n>/` | Button → scoped checkout |
| T9b | A second pull hard-resets the same checkout onto a newer PR head | Stale Scope |
| T8 | Full chain in one canvas: dispatch WORK, mergeable PR row | Two FEs sharing the pump |

[`tests/test_humangate_flow.py`](../tests/test_humangate_flow.py):

| # | Scenario | Catches |
|---|---|---|
| H1 | The target-label dropdown offers the repo's own labels | A gate that can only ever watch its default |
| H1c | An issue that loses the target label disappears on the next poll | Dead tickets staying on the board |
| H2 | AutoIntegrate reads the PR branch off a conflicting pull (`mergeable: false`) and posts a WORK hash whose `ref` is that branch | An agent sent to fix a conflict starting from `dev` |
| H2d | A clicked AutoIntegrate PR stays on the board disarmed ("fixing") through the next poll, and leaves once GitHub stops listing it | Two agents sent at the same conflict |
| H2e | After dispatch, `mergeable` null then `false` again keeps the PR on the board disarmed. `true` clears the stale mark and the row leaves | A recalculation looking like a resolved conflict |
| H2f | Changing the GIT URL drops that fix. A listing fetched for the previous repo cannot disarm the same PR number | A fix aimed at the previous repo |
| H3 | A PR with no head branch is listed but not dispatchable | Empty-ref orders |
| H4 | A mergeable PR is not on AutoIntegrate; `list_merge_prs` splits success vs failure | The two queues drifting apart |
| H4c | A conflict GitHub marks (`mergeable: false`) is on AutoIntegrate | Native `mergeable` is the queue |
| H5 | WorkDispatcher leaves `ref` empty. `DEFAULT_STARTING_REF` stays `dev`, the first candidate CloudFactory tries | A dispatcher that stamps a branch on every order |

Failure artifacts: `wait_until` writes a screenshot on timeout into
`tests/_artifacts/<test name>/`.

Do not fire PRManager's open-PR button in tests: it opens a real browser.
Do not fire `_on_vscode` / `_on_cursor`: they launch the real editor CLIs.

---

## Constraints

- Needs a display (Xvfb). A shown viewport at `(0, 0)` renders; minimized does not.
- One DPG context at a time per process. Do not `docker exec` pytest into the live canvas container.
- Requires Redis on `redis://127.0.0.1:6390/0`, or at an explicit `REDIS_URL` that is not the compose bus.
- `.vscode/settings.json` sets `REDIS_URL=redis://127.0.0.1:6379/0` for Windows integrated terminals. That is the live compose bus. Unset it (or point it at a throwaway server) before pytest; `redis_client` fences that URL today, but a test that reads `REDIS_URL` directly can still flush the operator database.
- Do not fire `_on_vscode` / `_on_cursor` (they launch the real editor CLIs).
