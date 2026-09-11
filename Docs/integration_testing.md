# Integration testing

MegaDesk's breakage is usually at a seam between two modules: a Redis field
renamed on one side, a consumer group that never acks, a widget callback that
stops firing. Unit tests on either side of that seam pass while the seam is
broken. The suite in [`tests/`](../tests/) boots the real canvas, presses the
real widgets, and asserts the real payloads.

Related: [`Docs/node_protocol.md`](node_protocol.md),
[`MegaDesk-Contracts/redis/README.md`](../MegaDesk-Contracts/redis/README.md).

The harness lives in
[`MegaDesk-Contracts/megadesk_contracts/testing/`](../MegaDesk-Contracts/megadesk_contracts/testing/).
It imports nothing from any node — node-specific pieces (which wire helpers to
build payloads with) are injected by `conftest`. GitHub REST is swapped on
`megadesk_contracts.human_gate.github_request`.

---

## Running

Canvas tests need a display. That is Xvfb (`DISPLAY=:99`) from
[`.cursor/start.sh`](../.cursor/start.sh) in the Cloud Agent image — not a
Windows desktop, and not the live `megadesk-canvas` compose process (one DPG
context per process). `pytest -m "not canvas"` needs no display.

```bash
conda activate MEGADESK
pip install -r requirements-dev.txt
pytest                  # from the repo root; canvas tests need DISPLAY + Redis
```

Redis is whatever `REDIS_URL` names; tests use DBs 14/15. Roughly 30 seconds.
Selecting subsets:

```bash
pytest tests/test_wire_contract.py   # no GUI, no Redis, no git
pytest -m "not canvas"               # everything that needs no display
pytest tests/test_nodeflow.py -k t6  # one seam
```

`pytest.ini` sets `testpaths` and declares the `canvas` / `redis` / `git`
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
| Address any widget | `megadesk::{member_id}::{suffix}` via `hosted_node_tag()` |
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

`frame_pump` is a module-global shared by every FE. Arm it relative to
`get_frame_count() + 1`, and call `frame_pump.reset()` when destroying a DPG
context. Coverage: [`tests/test_frame_pump.py`](../tests/test_frame_pump.py),
plus `test_first_node_on_an_empty_board_still_updates` in
[`tests/test_canvas_harness.py`](../tests/test_canvas_harness.py).

---

## Cloud pipeline under test

WorkDispatcher → CloudFactory → PRManager. Factory pipeline traffic is on
the process **ephemeral** Redis DB (0 on the live pair; 14 when pytest
isolates). Supervisor keys live on the persistent half and are not involved.
PRManager does not read Redis: it lists open PRs that merge-check marked
`mergeable` (or, with no check yet, GitHub's native `mergeable` field).

The middle of the chain is not testable in a fast loop: `CloudFactoryManager`
talks to Cursor's cloud API. **Cut at the VM boundary.** `FakeCloudFactory`
returns `bc-` ids and a canned PR URL. WorkDispatcher publishes a `CLOUDORDER`
pub/sub signal. PRManager is fed mergeable PRs through `FakeGh`, not
`CLOUDFINISHED`. Everything on both sides of that cut stays real.

The real CloudFactory BE is never launched from the dispatcher tests: with no
Supervisor alive, `DisplayEngine._maybe_launch_backend` logs and skips.

Writers emit canonical field names only. Tests assert that set — see
[`tests/test_wire_contract.py`](../tests/test_wire_contract.py).

`CLOUDORDER` fields: `order_id`, `repo_url`, `ref`, `title`, `instructions`,
`model`, `auto_pr`, `pictures`, `issue`. PRManager shows and opens mergeable
PRs; it does not consume `CLOUDFINISHED`.

---

## Harness

```text
MegaDesk-Contracts/megadesk_contracts/testing/
  __init__.py           # public surface
  harness.py            # CanvasHarness
  driver.py             # NodeDriver
  fakes.py              # FakeGh, FakeCloudFactory
  gitfloor.py           # real local git Floor fixture
tests/
  conftest.py
  test_frame_pump.py
  test_canvas_harness.py
  test_nodeflow.py              # WorkDispatcher → PRManager seams
  test_humangate_flow.py        # AutoIntegrate: conflicting PR → order ref
  test_merge_check.py           # mergeable status rollup (no canvas)
  test_node_runtime.py
  test_wire_contract.py
  test_cloudfactory_flow.py
```

### `CanvasHarness`

| Method | Behavior |
|---|---|
| `boot()` | `build_canvas(model)` with `GraphModel(path=<tmp>)`, viewport at `(0, 0)`, no Supervisor panel |
| `drop(node_name, position="auto")` | Catalog drop; returns a `NodeDriver` |
| `pump(n)` | `engine.sync_members()` + `render_dearpygui_frame()`, n times |
| `wait_until(pred, timeout=10)` | Pumps until true or raises `HarnessTimeout` with a screenshot |
| `screenshot(name)` | Into the per-test artifacts directory |
| `clear_board()` | Deletes every member, running each FE's cleanup |
| `shutdown()` | `clear_board()`, `frame_pump.reset()`, `destroy_context()` |

`wait_until` is required. Every FE in this chain updates through a background
thread → `_ui_queue` → frame-pump drain, so a fixed frame count is a race.

### `NodeDriver`

```python
d = harness.drop("work_dispatcher")
d.type_into("git_url", "https://github.com/acme/widgets")
harness.wait_for_widget(d, f"ticket_btn_{issue_id}")
d.select(f"ticket_model_{issue_id}", "high")
d.click(f"ticket_btn_{issue_id}")
```

`fire` and `click` go through `dpg.get_item_callback`. Callbacks are invoked
with as many of `(sender, app_data, user_data)` as their signature accepts.

### Fixtures

**`FakeGh`** — monkeypatches `github_request` on `megadesk_contracts.human_gate`
for the human gates and PRManager. It answers GitHub REST: repo GET, label
list/create, `GET /issues?labels=…`, issue label add/remove, `GET /pulls`, and
commit check-runs. Issue lists are filtered by
label (`agent-ready` vs whatever the WorkDispatcher dropdown targets).
`add_merge_success` / `add_merge_fail` register open PRs with a `mergeable`
check, the signal merge-check posts.

**`GitFloor`** — a real git Floor in a temp dir. A successful merge test always
pushes, so the fixture includes a pushable local `origin`.

### Redis isolation

Pytest points at the **14/15** pair via `REDIS_URL`, set in `conftest`
before any node is imported, and flushes both halves around every test. The
fixtures refuse to flush live 0/1. If `REDIS_URL` already names a non-live pair,
conftest honors it.

---

## Scenarios

[`tests/test_nodeflow.py`](../tests/test_nodeflow.py):

| # | Scenario | Catches |
|---|---|---|
| T1 | Click a ticket row. Assert `CLOUDORDER` gained one entry with the canonical fields (`order_id`, `repo_url`, `ref`, `title`, `instructions`, `model`, `auto_pr="true"`, `issue`). | Field renames |
| T1b | Empty issue body dispatches with `instructions` = title | Body/title fallback inverted |
| T2 | Row model combo `high` → payload `model` `claude-opus-5` | Per-row widget → payload |
| T2b | GitHub repo GET failing surfaces on `status_text` | Errors swallowed |
| T4 | Seed a mergeable PR, pump. Row widgets exist, open-PR / pull / vscode / cursor visible | GitHub list → GUI; frame-pump drain |
| T4b | An `agent-ready` issue is never rendered on PRManager | Queue filter inverted |
| T5 | An unscored or conflicting PR is not listed on PRManager | Status filter inverted |
| T5c | An open PR GitHub already marks mergeable (no merge-check run) is listed | Cloud PRs on repos without Actions |
| T7 | Click dismiss. Row gone, GitHub PR still open | Local hide vs GUI teardown |
| T9 | Click pull. PR head lands under `PR_SCOPE_ROOT/<repo>/pr-<n>/` | Button → scoped checkout |
| T9b | A second pull hard-resets the same checkout onto a newer PR head | Stale Scope |
| T8 | Full chain in one canvas: dispatch a CLOUDORDER, mergeable PR row | Two FEs sharing the pump |

[`tests/test_humangate_flow.py`](../tests/test_humangate_flow.py):

| # | Scenario | Catches |
|---|---|---|
| H1 | The target-label dropdown offers the repo's own labels | A gate that can only ever watch its default |
| H1c | An issue that loses the target label disappears on the next poll | Dead tickets staying on the board |
| H2 | AutoIntegrate reads the PR branch off a failed `mergeable` status and dispatches a `CLOUDORDER` whose `ref` is that branch | An agent sent to fix a conflict starting from `dev` |
| H2d | A clicked AutoIntegrate PR leaves the bar and stays gone on the next poll | Two agents sent at the same conflict |
| H3 | A PR with no head branch is listed but not dispatchable | Empty-ref orders |
| H4 | A mergeable PR is not on AutoIntegrate; `list_merge_prs` splits success vs failure | The two queues drifting apart |
| H4c | A conflict GitHub already marks (`mergeable: false`, no merge-check run) is on AutoIntegrate | Cloud PRs on repos without Actions |
| H5 | WorkDispatcher leaves `ref` empty, so the factory falls back to `dev` | A default branch quietly becoming mandatory |

Failure artifacts: `wait_until` writes a screenshot on timeout into
`tests/_artifacts/<test name>/`.

Do not fire PRManager's open-PR button in tests: it opens a real browser.
Do not fire `_on_vscode` / `_on_cursor`: they launch the real editor CLIs.

---

## Constraints

- Needs a display (Xvfb). A shown viewport at `(0, 0)` renders; minimized does not.
- One DPG context at a time per process. Do not `docker exec` pytest into the live canvas container.
- Requires Redis at `REDIS_URL` (tests set 14/15 in `conftest`).
- Do not fire `_on_vscode` / `_on_cursor` (they launch the real editor CLIs).
