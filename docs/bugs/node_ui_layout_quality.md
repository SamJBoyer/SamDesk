Status (2026-11-13): implemented; this note is now a historical proposal. In tree: the layout kit (`source/contracts/samdesk_contracts/layout.py`: tokens, `node_body_theme`, `status_line`, `row`, `button`, `combo`, `list_well`, `list_row`, `fit_width`, `LayoutScope`), `tools/scripts/node_preview.py`, `tests/test_layout_kit.py`, `tests/test_node_layout.py` with an empty `KNOWN_FAILING` table, the node mode in `.cursor/skills/visual-qa/SKILL.md`, and `docs/policies/node-style.md`. No `width=-1` is left in `source/nodes/`. Leftovers: the visual-qa skill still names `scripts/node_preview.py` (the script is under `tools/scripts/`), and the `Docs/STYLE.md` and `Nodes/...` paths in the body are outdated. The tests were not run for this check.

# Node UIs built by agents come out stretched and badly spaced: add a shared layout kit, node screenshots, and layout tests

## Problem

Node front-ends written by agents usually look bad: widgets stretch across the
node, spacing is inconsistent, text gets clipped, and big empty regions appear.
The node `AGENTS.md` files ask for good-looking, space-conservative UI, but
nothing in the repo makes that achievable or checks for it.

## Root causes

1. **Agents never see the node they built.** `.cursor/skills/visual-qa` only
   checks that the whole canvas fills the display (letterboxing). No step
   renders or inspects a single node, so a stretched node passes every check.
2. **The rules describe taste, not measurements.** `AGENTS.md` says "pretty",
   "conservative of space", "appropriate padding" and "conform to the current
   style", none of which is testable. `Docs/STYLE.md` does have real numbers
   (widths 160/170/216/220/320, item spacing 8x5, node padding 10x8, frame
   padding 4x3, rounding 4/7), but:
   - the node `AGENTS.md` files never link to it;
   - it names `nodes/base.py` and `src/aether_canvas.py` as the source of
     truth, and neither file exists (the real tokens are in
     `contracts/samdesk_contracts/chrome.py` and
     `canvas/engine/theme.py`).
3. **Every node builds its layout from scratch with pixel arithmetic.**
   `samdesk_contracts/chrome.py` shares colors but has nothing for layout.
   Nodes hand-compute widths from the panel width, for example
   `Nodes/WorkDispatcher/ticket_dispatcher_app.py`:
   - `label_pad = max(8, self._panel_w - LABEL_W - 20)`
   - `max(64, self._panel_w - ISSUE_W - MODEL_W - 48)`

   Combined with `width=-1` (fill the parent) and a separate padding and
   spacing theme in each node, this produces the stretched look. Nine node
   files each set these values their own way, and agents copy the nearest
   example.
4. **`layout.png` has no dimensions.** Agents get the order of elements right
   but guess the sizes.
5. **Zoom scaling is "up to the node".** Each node implements
   `zoomable_items()` / `on_zoom()` differently.

## Proposed solution

Do the work in the order below; each part is independently useful.

**Constraints:** do not edit any `AGENTS.md` or `README.md`, and do not add or
change public node API functions (anything in an `API.md`). Everything here is
shared private helpers, tests, scripts and docs.

### 1. Shared layout kit: `contracts/samdesk_contracts/layout.py`

One module that owns every size and spacing decision so nodes stop doing
arithmetic.

- **Tokens** (from `Docs/STYLE.md`):
  - `W_XS=160, W_S=170, W_M=216, W_L=220, W_XL=320`, plus `ROW_H`, `LAMP`
  - `ITEM_SPACING=(8, 5)`, `NODE_PADDING=(10, 8)`, `FRAME_PADDING=(4, 3)`,
    `ROUND_CONTROL=4`, `ROUND_NODE=7`
  - Export `ALLOWED_WIDTHS` as a frozenset.
- **One shared Dear PyGui theme** built once: `node_body_theme()` returns a
  cached tag with the spacing, padding, rounding and colors from `chrome.py`.
  It replaces each node's hand-rolled `ticket_theme`, `row_theme`, etc.
- **Composable builders.** All take `parent` and `tag`, return the tag, and
  register their width with the zoom helper:
  - `status_line(parent, tag)`: one muted text line
  - `row(parent, tag)`: a horizontal group with standard spacing (context
    manager)
  - `button(parent, tag, label, width=W_S, tooltip=..., callback=...)`
  - `combo(parent, tag, items, width=W_S, tooltip=...)`
  - `list_well(parent, tag, rows, row_h=ROW_H, width=W_XL)`: a bordered
    scroll list sized to a row count, never `width=-1`
  - `list_row(parent, tag, cells)`: a fixed-height row whose cells are
    `(kind, width, ...)`; exactly one cell may be `flex`, and its width is
    computed once from the tokens, not from the node width
  - `tooltip(tag, text)`
- **Width helper:** `fit_width(*fixed, total=W_XL)` returns the one flex
  width. This is the only place width math is allowed.
- **Zoom:** `LayoutScope` records every `(tag, base_w, base_h)` the builders
  create, so a node's `zoomable_items()` becomes
  `return self._layout.zoomable_items()`, and `on_zoom` scales everything with
  `samdesk_contracts.zoom.scaled_size`.
- **Unit tests** in `tests/test_layout_kit.py` (not canvas-marked): the tokens
  match `STYLE.md`, `fit_width` never goes negative, and `LayoutScope` records
  what the builders created.

### 2. Per-node screenshot harness: `scripts/node_preview.py`

Renders one node on its own so an agent can look at it.

- Usage:
  `python scripts/node_preview.py <catalog-name> [--state empty|one|many|long] [--zoom 1.0 2.0]`
- Boot a bare Dear PyGui context with the canvas theme
  (`canvas/engine/theme.py`) and a node editor, and host the node
  through the same `FeSpec.build` path as `engine/samdesk_member.py`, so the
  node sees exactly the parent and content tags it gets on the real canvas.
- Fixture states come from an optional `preview_fixtures(state) -> dict`
  private helper next to each node's app, which fills the UI queue with fake
  data. Nodes without fixtures render only `empty`. No Redis or network
  access; stub `redis_connect` so it fails fast.
- Render a few frames, then call `dpg.output_frame_buffer` to write
  `preview/nodes/<name>_<state>_<zoom>.png`. Crop to the node's rect using
  `dpg.get_item_rect_min/size` on the node tag.
- Must run inside the container (Xvfb), e.g.
  `docker compose exec samdesk-canvas python scripts/node_preview.py git`.
  Document both host and container invocations.
- Add a **node mode** to `.cursor/skills/visual-qa/SKILL.md`: after changing
  any node front-end, run the node preview for all states and both zooms,
  read every PNG with the image tool, and go through the checklist in
  section 5 before finishing. Limit it to 3 rounds of fixes.

### 3. Automated layout checks: `tests/test_node_layout.py` (`@pytest.mark.canvas`)

Reuse the harness in-process (factor its boot code into an importable module,
e.g. `tests/node_harness.py`). For every catalog node, for each available
fixture state at zoom 1.0 and 2.0, walk the Dear PyGui item tree under the
node's content tag after a few rendered frames and assert:

- **No clipped text:** for text and button items, `dpg.get_text_size(label)`
  width is at most the item's rect width minus frame padding (use the tooltip
  for the full text instead).
- **No overflow:** every item's rect lies inside the node's rect, minus
  `NODE_PADDING`.
- **No large empty regions:** the union of child rects covers at least ~70%
  of the content area's height and width (tune the threshold on the golden
  node, then freeze it).
- **Width discipline:** every interactive item's width at zoom 1.0 is in
  `layout.ALLOWED_WIDTHS`, or is the single flex cell of a `list_row`.
- **Proportional zoom:** every item's rect at zoom 2.0 is about 2x its rect
  at 1.0 (within 2px).
- **Tooltips:** every interactive item has a tooltip child (this is already
  an `AGENTS.md` rule).

At first, list known-failing nodes in an `xfail` table at the top of the test
with a one-line reason each, and remove entries as nodes are migrated. Follow
`TESTING.md`: canvas tests run serially and must not add `pytest-xdist`.

### 4. Golden reference node

Migrate one small node fully onto the kit (suggest `Nodes/Git`, then
`Nodes/WorkDispatcher`, the worst offender). It must pass section 3
with no xfail, and its preview PNGs must look right at both zooms. Then
migrate the remaining nodes one per PR, removing their xfail entries as they
go. Don't change node behavior, tags or `API.md` while migrating: only layout
code moves.

### 5. Docs

- `Docs/STYLE.md`: point "source of truth" at `samdesk_contracts/chrome.py`,
  `samdesk_contracts/layout.py` and `canvas/engine/theme.py`
  instead of the non-existent AETHER paths. Add a short "Building a node UI"
  section: use the layout kit, never use `width=-1` or compute widths from
  the panel width, name the golden node, and run the node preview.
- Add a pre-ship checklist, which agents walk through against the PNGs:
  - nothing stretches past its content
  - there is no gap bigger than one row height
  - no text is truncated
  - widths come from the token set
  - the header is padded
  - everything scales cleanly at 2x
- `Docs/ROBOTS.md`: document `samdesk_contracts.layout`,
  `scripts/node_preview.py` and the new test.
- Optional per node: a `layout.spec.md` next to `layout.png` listing each
  element's width token and row height.
- **For a human (agents can't do this):** add a line to each node `AGENTS.md`
  pointing at `Docs/STYLE.md` and the node-mode visual QA step.

### Out of scope / notes

- `contracts/samdesk_contracts/host.py` (a NiceGUI-backed widget
  registry) is not imported anywhere, and its theme functions do nothing. The
  live canvas uses real Dear PyGui. Don't build on `host.py`; deleting it can
  be a separate cleanup.

## Acceptance criteria

- [ ] `samdesk_contracts/layout.py` exists with the tokens, the shared theme,
      the builders, `fit_width` and `LayoutScope`, plus passing unit tests.
- [ ] `scripts/node_preview.py <name>` writes cropped PNGs for each state and
      zoom inside the container.
- [ ] `tests/test_node_layout.py` runs under `pytest -m canvas`; the golden
      node passes with no xfail, and every other node is either passing or
      xfailed with a reason.
- [ ] The golden node's front-end uses only the kit: no `width=-1`, no width
      math derived from the panel width, no private padding or spacing theme.
- [ ] `visual-qa` has a node mode, and `STYLE.md` and `ROBOTS.md` are updated.
- [ ] Preview PNGs of the golden node (before and after, 1x and 2x) are
      attached to the PR.
