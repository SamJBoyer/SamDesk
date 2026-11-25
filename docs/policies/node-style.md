# Node style

Policy for implementing SamDesk nodes: why they exist, how to shape their API and GUI, and the canvas visual language they must match.

This file is canonical. Node packages and `.cursor/skills/setup-node/AGENTS.md` hold a one-line pointer here; do not copy these rules into them.

**Tokens live in code — import them, never restate values:**

| Source | Owns |
|---|---|
| `source/contracts/samdesk_contracts/chrome.py` | Colors, status colors, node costumes |
| `source/ui/samdesk_ui/layout.py` | Widths, spacing, padding, row height, the layout kit |
| `source/canvas/samdesk_canvas/board/theme.py` | Canvas theme |

Values in this document explain the tokens; the code is the source of truth.

---

## Purpose

Nodes should be simple and useful. A node exists for at least one of two reasons:

1. **Visual information** — text, graphs, diagrams, flowcharts, color, and motion that present useful state and reduce cognitive load. Motion cues (pulsing lights and the like) are fine when they carry signal.
2. **Flow control** — an interface the user employs to steer the graph or feed it information in real time. The user always designs flow-control use cases explicitly.

A node with neither should not exist.

---

## API

Treat a node as an object with public and private functions.

- **Public** functions are reachable by the user, an agent, or the Canvas (for testing). Document them in **API.md** at the package root. Do not add new public API without consulting a person.
- **Private** helpers use name-mangled underscores.

Public methods are **stateless** by default; first-class methods are acceptable. Example: `LIST_TICKETS` returns ids; `SEND_TICKET` takes one of those ids.

---

## Package files

Read the node's **README.md** before editing, and put front-end and back-end code in the right modules for that package.

| File | Required | Contents |
|---|---|---|
| `API.md` | Yes | Public API (see the setup-node skill) |
| `AGENTS.md` | Yes | Exactly: `Follow docs/policies/node-style.md.` |
| `layout.png` | Yes, for nodes with a GUI | Target layout |
| `layout.spec.md` | Optional | Width token and row height for each element in `layout.png` |
| `parameters.yaml` | When the node takes graph parameters | Parameter names |
| `secrets.yaml` | When any code in the package reads a credential | Secret names |

`parameters.yaml` and `secrets.yaml` sit **beside the `SamDesk.nodes` entry module** (the `*_node.py` next to `pyproject.toml`) and share one format: a flat list of env-var-shaped names, one per line, `#` for end-of-line comments. **Names only — never values**, not in the repo, graph, logs, or prompts.

```text
- GIT_URL   # repo this node uses
- MAX_DEPTH # rows reserved in the well
```

### Graph parameters (`parameters.yaml`)

Values the canvas saves per member and hands back on graph load. A parameter is **not** a secret and **not** a host path — folder access uses a grant name on the graph.

- `PARAMETERS = load_parameter_names(__file__)` — always call it; with no file it returns an empty tuple.
- In `get_fe_spec(parameters=...)`, call `normalize_parameters(parameters, PARAMETERS)`. Pass `parameters=PARAMETERS` and `read_parameters=` on `FeSpec` when Capture should persist the values.
- Put only the names the back-end needs on `FeSpec.backend_parameters` (the Supervisor launch packet).

### Secrets (`secrets.yaml`)

Required when the package calls `get_secret` or does anything `tests/test_secret_policy.py` treats as secret-shaped. The test runs for front-ends too (they share the canvas process), so undeclared use fails CI.

- `SECRETS = load_secret_names(__file__)`, then `BeSpec(..., secrets=SECRETS)`.
- Read values only through `samdesk_contracts.secrets.get_secret(name)` — never `os.environ` / `os.getenv`.

Host setup (1Password, `SAMDESK_SECRETS_DIR`, Supervisor `scoped_env`, log redaction, folder grants) lives in `docs/robots/ROBOTS.md` (Host secrets).

---

## Building a node UI

### Rules

- **Follow `layout.png`.** Improve spacing and style where it helps. Every API method needs a matching UI element; if `layout.png` doesn't line up with the API, stop and ask the user.
- **Use `samdesk_ui.layout`.** Copy the golden node, `source/Nodes/GhAccessNode/gh_access_app.py`, not an older node.
- Build inside `with LayoutScope():`. Return `scope.zoomable_items()` from `zoomable_items()` and attach `scope.apply_zoom`.
- Bind `layout.node_body_theme()` on the body. Do not build a private padding or spacing theme.
- **Widths come only from tokens** (`W_XS` … `W_XL`), which cluster around **160 / 170 / 216 / 220 / 320**. The one exception is the single `FLEX` cell of a `list_row`, sized by `fit_width` from other tokens. Never use `width=-1` or compute a width from the panel or node width.
- **Lists** are `list_well(rows=N)` of `list_row`s; height comes from the row count, not leftover space.
- **Every interactive item** gets a DPG tag (so tests and tools can reference it) and a `tooltip=`.
- **Connections** follow the connection types in `source/canvas/docs/canvas.md`.

### Space and copy

Nodes share the canvas, so be space-conservative: proper padding, no large empty regions. On the node face, never show long GUIDs, raw id tags, full logs, clipped text, or text explaining what a control does — explanations go in tooltips.

### Anatomy

A node is a small instrument on the bench:

1. Title bar and 1.4px outline in the node's identity color (see Node identity).
2. Title `  NAME` — leading spaces, ALL CAPS, one word. The index caption is not drawn.
3. Inputs on the left, outputs on the right, guts in the middle, in a single narrow column: combo → sliders/knobs → preview → pins.
4. At most one living preview (sparkline, swatch, plot, cinema) when the node has state worth seeing. Previews are part of the instrument, not cards inside cards.
5. Telemetry line: `NAME     key values` with wide spaces. Help blurb: two short lines (see Voice).

Item spacing **8×5**, node padding **10×8**, frame padding **4×3**. Standard preview sizes: sparkline 216×36, swatch 216×22, plot 320×92, cinema 320×210. Checkboxes and knobs sit directly on the body; only plots, drawlists, and the swatch are recessed.

### Verify

After any front-end change, run `python tools/scripts/node_preview.py <name>` for every state at 1x and 2x, read each PNG, and walk the checklist below (see the `visual-qa` skill, node mode). `pytest -m canvas tests/test_node_layout.py` checks the measurable half.

### Pre-ship checklist (against the PNGs)

- [ ] Nothing stretches past its content
- [ ] No gap bigger than one row height (`ROW_H`)
- [ ] No text is truncated; full text lives in a tooltip
- [ ] Every width is from the token set
- [ ] The header is padded
- [ ] Everything scales cleanly at 2x
- [ ] Colors come from `chrome.py`; saturated color only on typed things (pins, cables, status)
- [ ] Text is `PAPER` or `MUTED`; lowercase except brand, node titles, and node names
- [ ] Corners 0 (window) / 4 (control) / 7 (node); no shadow, gradient, or glow on chrome
- [ ] Any motion is data, not decoration
- [ ] Anything floating on the graph is smaller and quieter than the nodes

---

## Visual language

A night studio instrument, not a dashboard: a dark navy workbench, nodes that read as instruments, cables in typed colors, and copy that sounds like a technician talking to the machine. Squint and you should see **black field → colored title bars → colored threads → almost nothing else**.

### Principles

1. **The graph is the product.** Menus, HUD, status, telemetry, and minimap stay darker, smaller, and less interesting than the graph.
2. **Color is grammar.** Saturated color appears only on cables/pins (typed) and status lamps. Node title hues are costume, not a new language.
3. **Near-black navy, never pure black or charcoal gray.** True black means a mis-sized window — a bug.
4. **Motion is the signal itself.** Cables brighten with their value; plots move. No static neon, no decorative animation.
5. **Quiet type, loud nouns.** Lowercase short copy; emphasis only on brand, node titles, and pin types.
6. **Milled aluminum.** Flat, opaque, slightly rounded. Glow lives only inside viewports like STAGE.

---

## Palette

RGBA 0–255; hex is the same RGB. Hover and press only *lift* the same navy — never jump hue family.

### Surfaces

| Token / role | RGB | Hex | Use |
|---|---|---|---|
| Grid field | `8, 9, 14` | `#08090E` | Node editor background |
| Recede chrome | `8, 10, 16` | `#080A10` | Menu, title, minimap, plot and cinema wells |
| `INK` | `10, 12, 18` | `#0A0C12` | Window, child, app ground |
| Popup | `14, 16, 24` @ 250 | `#0E1018` | Menus, floating panels |
| `NODE_BG` | `16, 18, 26` | `#10121A` | Node body |
| Frame | `22, 26, 36` | `#161A24` | Inputs, combos, sliders |
| Button | `28, 34, 48` | `#1C2230` | Idle controls |

| State | RGB | Hex |
|---|---|---|
| Node hovered | `20, 22, 32` | `#141620` |
| Node selected | `24, 26, 38` | `#181A26` |
| Frame hovered | `32, 40, 56` | `#202838` |
| Frame active | `40, 52, 72` | `#283448` |
| Button hovered | `44, 62, 84` | `#2C3E54` |
| Header hovered | `44, 58, 82` | `#2C3A52` |
| Button active | `20, 140, 160` | `#148CA0` |

### Text and lines

| Token / role | RGB | Hex | Use |
|---|---|---|---|
| `PAPER` | `228, 232, 240` | `#E4E8F0` | Primary text — cool, never `#FFFFFF` |
| `MUTED` | `140, 150, 168` | `#8C96A8` | Captions, HUD stats, secondary labels |
| Hint | `90, 98, 114` | `#5A6272` | Bottom keymap |
| Border / separator | `36, 42, 58` | `#242A3A` | Hairlines |
| Grid line | `26, 30, 42` | `#1A1E2A` | Fine grid |
| Grid primary | `42, 50, 70` | `#2A3246` | Every Nth grid line |

White is reserved for *events*: selected cables, gate flashes, bloom rims.

### Cable kinds

The only saturated colors on pins, pin labels, and cables. Shape plus color is the type key — no extra icons.

| Kind | Color | RGB | Hex | Pin shape |
|---|---|---|---|---|
| signal (continuous) | `SIGNAL` | `64, 220, 255` | `#40DCFF` | Filled circle |
| color (RGB payload) | `COLOR` | `232, 92, 196` | `#E85CC4` | Filled triangle |
| gate (binary trigger) | `GATE` | `255, 186, 72` | `#FFBA48` | Filled square |
| work, why, work_order, task (addressing) | `WORK` | `176, 96, 255` | `#B060FF` | Hollow circle |
| model, json | `COLOR` | | | Hollow square (model), hollow circle (json) |
| folder | `SIGNAL` | | | Hollow triangle |
| when | `GATE` | | | Hollow triangle |
| repo | `REPO` | `48, 196, 176` | `#30C4B0` | Hollow square |
| target | `TARGET` | `196, 214, 72` | `#C4D648` | Hollow square |
| command | `COMMAND` | `132, 156, 255` | `#849CFF` | Hollow square |

Addressing cables share purple. REPO, TARGET, and COMMAND are string cables, hollow squares like model, each with its own accent. A saved `gh` or `git` cable seats on REPO; no node offers `gh`. Slider grabs, check marks, box-select, and the minimap outline also use `SIGNAL`. A new cable kind gets a token here and in `chrome.py`. Do not restate the RGB in a node.

### Status

Import these from `samdesk_contracts.chrome`; never restate the RGB in a node or panel.

| Meaning | Token | RGB | Hex | Aliases |
|---|---|---|---|---|
| Success | `GREEN` | `72, 220, 148` | `#48DC94` | `STATUS_SUCCESS`, `STATUS_OK` |
| Failure | `CHERRY` | `248, 92, 112` | `#F85C70` | `STATUS_FAILURE`, `STATUS_FAIL` |
| Pending | `BLUE` | `72, 148, 250` | `#4894FA` | `STATUS_PENDING`, `STATUS_LIVE` |
| Warning | `ORANGE` | `255, 138, 46` | `#FF8A2E` | `STATUS_WARNING`, `STATUS_WARN` |

`STATUS_COLORS` maps `"success"`, `"failure"`, `"pending"`, `"warning"` to these. Idle (before a result) is `MUTED` (`STATUS_OFF`). Status colors stay off cables; cable colors stay off status. Never stock `#FF0000` / `#00FF00`.

### Node identity

Each node gets a title bar and outline in one hue family; the body stays `NODE_BG`.

| Node | Title | Hover | Reads as |
|---|---|---|---|
| PULSE | `#125C6E` | `#1C8296` | Source / teal |
| CHROMA | `#70245C` | `#A83A84` | Alchemy / magenta |
| STAGE | `#243076` | `#485CBE` | Cinema / indigo |

Prefer reusing one of these. A new costume is a dark, slightly desaturated hue that hints at the node's job, with a hover ~1.4–1.6× brighter in the same hue, and a `help_color` that is a readable cousin of it (or the pin type the node is about). Never use a full cable color as a title bar.

### Other surfaces

- **Slider grab** `SIGNAL`; active `#B4F5FF`.
- **Box-select / minimap:** `SIGNAL` fill alpha 28, outline 160–170, minimap canvas fill 40. Minimap node bodies `(40, 48, 68)`, links `SIGNAL`.
- **Plot:** chrome off (no title, menus, box select, mouse pos, inputs, X ticks; Y grid on without labels). Line `SIGNAL`, background `#080A10`, border `#1E2432`. Sparklines overlay the word `live`.
- **Swatch:** filled with the output color, rim `(255, 255, 255, 30)`, rounding 3. An unconnected color input shows dead slate `(90, 100, 120)`.
- **Cinema well:** fill `#06080E`, inner wash `#080A10` at trail alpha, rim `(40, 48, 64, 90)`, rounding 4.

---

## Material and shape

Anodized instrument panel in a dark room.

- Surfaces are opaque, flat, slightly cool. Depth comes from value steps (ink → node → frame → paper), not shadows.
- Borders are 1–1.4px, `#242A3A` or the node's title color.
- Recessed wells sit one step darker than the node body with a thin cool rim.
- Rounding: **4** on frames, controls, and wells, **7** on node corners, **3** on slider grabs, **0** on app windows (flush with the viewport). Knobs and pills may be rounder.
- Anti-alias every line and fill.

Forbidden on chrome: glow, glassmorphism, drop shadows, gradients, rainbow borders, pure black fills, warm-gray dark mode, vibrancy. Inside a viewport (STAGE), stacked translucent circles and fat low-alpha strokes may fake bloom — that is a drawing, not a window style.

---

## Typography

Humanist sans already on the machine: **Segoe UI** (Windows), **DejaVu Sans** / Liberation Sans (Linux). Override with `SAMDESK_FONT` / `SAMDESK_FONT_BOLD`. No display serifs or ligature fonts.

Everything is **16px regular** except the brand `SAMDESK` (18px bold). Color: body `PAPER`; HUD and secondary labels `MUTED`; pin labels their kind color; keymap hint gray.

Node fonts scale with zoom in 1px steps from 8 to 40 (`round(16 * zoom)`). Chrome stays 16/18.

Text texture:

- The index string (`01   gate`) stays on the costume and is not drawn on the node.
- Pin labels: lowercase, space-padded so columns align (`signal    `, `gate      `).
- Stats: `5 cables    23 fps    t 71.6s    100%` — spaces as gutters, no punctuation, `t` as unit prefix.
- Telemetry: node name in CAPS, fixed-feeling columns. `GATE` when on, `off` / `····` when off.
- No Title Case chrome. The subtitle is `samdesk canvas`.

---

## Cables

Cables are the most visible element — treat them as the brand.

- Smooth Bézier, **2.6px**, anti-aliased, ~0.15 segments per unit length.
- One output may feed many inputs; each input takes one cable. Crossings are fine — no orthogonal routing.
- No arrows, animated dashes, or particles. Brightness *is* the animation.
- Mismatched kinds refuse to connect and the status line says why. A wildcard output may feed a poll input; not the reverse.
- Pin radius ~6.5, hover ~12, offset 4.

### Values

A cable is one of two classes. DATA is every kind except WHEN: one flat `dict[str, str]`, held live by the producer and read when a WHEN fires or when the face paints. WHEN carries nothing. `emit()` is the event, and it is the only event. A seated DATA cable is supplied. The face says `unplugged` when a required pin has no cable, and `empty` when the seated value is `{}` or lacks a required key. It does not say `missing` for a seated pin.

Keys, the work-order merge, `cable_value.check`, and the tickets that land this are `docs/policies/cable-value.md`.

`CableGraph.write` still stores the value a producer passes. The brightness table below is what `paint_links` does. The engine ticket is what makes write, read, and that table follow the policy. A node moves onto the new value in its own ticket from that file.

Brightness follows energy. Idle cables are their hue at roughly 0.28–0.35:

| Kind | Rule |
|---|---|
| signal | `SIGNAL × 0.35` → full, by `0.25 + 0.75 * \|v\|` (interpolates) |
| gate | `GATE × 0.28` → full when value > 0.5 (snaps) |
| color | The RGB on the wire, full alpha |
| work, why, work_order, task | Always full `WORK` — addressing has no magnitude |
| gh, folder | `SIGNAL × 0.32` → full when the name is non-empty |
| model, repo, target, command | That kind's accent × 0.32 → full when the string is non-empty |
| json | `COLOR × 0.32` → full when the packet has a delivery |
| when | `GATE × 0.32` → full, by pulse magnitude |

Hover a pin or cable by scaling RGB ×1.20–1.25. Selected cables are `#FFFFFF` — the only time a cable leaves its type color.

---

## Motion

The clock runs unless PAUSED. Every frame, node `evaluate()` writes pins, cables repaint from those values, and sparklines, plots, swatches, and STAGE particles advance.

Inside viewports:

- Bloom: a fat, dim (~28 alpha) copy under a bright core — orbits, ripples, barrage, EQ.
- Gate on: a 1.5px white rectangle around the cinema at alpha 50; orbits add a white ring. Otherwise white appears only as a 25–60 alpha rim on discs.
- Drawings may use the patched RGB plus `shift_hue` for siblings.
- Trail is a dark translucent wash (`fade = 18 + trail * 40`), not motion blur.

FPS in the HUD is informational. No spinners.

---

## Canvas chrome

```
┌ menu bar (Graph, View) ─────────────────────────────────────┐
│ SAMDESK  samdesk canvas                               stats │
├─────────────────────────────────────────────────────────────┤
│                        node graph                           │
│                                              [telemetry]    │
│                                              [minimap]      │
├─────────────────────────────────────────────────────────────┤
│ status note                         keymap (whisper)        │
└─────────────────────────────────────────────────────────────┘
```

- **Reservations:** 80px top, 40px bottom. The borderless editor fills the rest. On a filled display the viewport is undecorated and flush to `(0, 0)`; letterboxing is a layout failure.
- **Top row:** brand, muted subtitle, stats, with ~16–18px spacers. Nothing centered or right-aligned.
- **Menus:** plain `Graph`, `View`. Shortcuts go in the label after two spaces: `Pause / resume  (Space)`.
- **Bottom:** last note in `MUTED` at left, keymap in hint gray at right. Hairline separators above and below the editor.
- **Telemetry:** floats top-right (`viewport width - 330`, y ≈ 72), 300×250, no collapse. A readout, not a control surface.
- **Help:** 520×460, hidden until F1.
- **Minimap:** bottom-right of the editor; a ghost of the graph.
- **Grid:** 28px spacing. It should nearly disappear until you pan — if you notice it before the cables, it is too bright.

---

## Voice

Write like a patch bay, not a settings app.

- Short fragments, physical verbs: seated, unplugged, cut, twist, watch, blocked, rewire.
- Middots for parallel facts, em dash for consequence, arrows for direction: `linked  pulse.signal  →  chroma.drive`.
- Node names in CAPS, roles lowercase.
- Status line is present tense and specific: `blocked — color cannot feed a signal pin`, not `Invalid connection`.
- Failures go to the status line, never a dialog or toast: `error — node pulse failed  (see logs)`.
- Help blurbs are two lines — what it *is*, then what you *patch*: `Oscillator. Pick a waveform, twist frequency / amplitude.`
- No Title Case, marketing words, emoji, exclamation points, full stops in HUD stats, or sentence-long button labels.

Canonical phrases — reuse their rhythm:

- `samdesk canvas`
- `drag a pin · cables are typed`
- `demo patch seated — twist PULSE and watch STAGE`
- `canvas unplugged`
- `cable cut`
- `blocked — connect an output to an input`
- `middle-drag pan  ·  wheel zoom  ·  ctrl-click a cable to cut  ·  del selected cables`
- `Space  pause    wheel  zoom    Del  cut selected cables    F1  this panel`
- `Nodes on this canvas. Typed cables. One living graph.`

---

## Anti-patterns

The look dies when any of these appear:

- Accent colors as panel backgrounds, or purple as decoration
- White body text, or gray text on gray
- Centered dashboards, card grids, hero numbers
- Icon fonts in the HUD, badge counts, error toasts, paused-state red
- Thick (4px+) borders, or 0-radius nodes beside 16-radius buttons
- Letterboxed black bars around the canvas

## Porting to another toolkit

Rebuild in this order; skipping a layer is how ports go generic-dark: grid field → typography → cable colors on pins, labels, and cables → node bodies → energy-driven Bézier cables → flat chrome → patch-bay status line → one thing that moves because the graph is running (cable brightness is enough).
