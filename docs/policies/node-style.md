# Node style

Policy for implementing SamDesk nodes: why they exist, how to shape API and GUI, and the full canvas visual language.

**Canonical source:** this file replaces per-node AGENTS.md boilerplate under source/Nodes/ and .cursor/skills/setup-node/AGENTS.md. Node packages keep a one-line pointer here; do not duplicate these rules.

**Tokens in code:** colors and node costumes in source/SamDesk-Contracts/samdesk_contracts/chrome.py, sizes and spacing in source/SamDesk-Contracts/samdesk_contracts/layout.py, canvas theme in source/SamDesk-Canvas/engine/theme.py.

---

## Purpose

Nodes should be simple and useful. They exist for two reasons:

1. **Visual information** — texts, graphs, diagrams, flowcharts, colors, and motion that present useful state while reducing cognitive overhead. Visuals should be clear and aesthetically pleasing (pulsing lights and similar cues are fine when they carry signal).
2. **Flow control** — an interface the user employs to control the graph or add information in real time. Flow-control use cases are always designed explicitly by the user.

Nodes without clear visual information or flow control should not exist.

---

## API design

Treat a node as an object with public and private functions.

- **Public** functions are reachable by the user, an agent, or the Canvas for testing.
- **Private** helpers use name-mangled underscores; implement as needed.

Document public functions in **API.md** at the node package root. Do not add new API surface without consulting a person.

Public methods are **stateless** by default; first-class methods are acceptable. Example: LIST_TICKETS and SEND_TICKET — to send a ticket, use the id from LIST_TICKETS.

---

## GUI design

- Follow **layout.png** in the node folder for layout. Improve spacing and style when it improves the result.
- Every API method needs a matching UI element. If layout.png does not line up with the API, stop and ask the user.
- When implementing connections, follow the Canvas guide on connection types and styles (see source/SamDesk-Canvas/docs/canvas.md).
- **Every interactable GUI element must have a DPG tag** so tests and tools can reference it.

### Space and copy on the node

Nodes share the canvas with others:

- GUIs must be **space-conservative**: appropriate padding, no large empty regions.
- **Never** show long GUIDs, raw id tags, full logs, or clipped text on the node face.
- **Do not** use on-node text to explain what a control does — put explanations in **tooltips**.

---

## New node package files

At minimum:

- API.md — public API (see setup-node skill)
- AGENTS.md — exactly: Follow docs/policies/node-style.md.

Read the node’s **README.md** before editing. Place front-end vs back-end code in the appropriate modules for that package.

---

## Visual language

How to make something feel like this canvas: a night studio instrument, not a dashboard.

The graph is the product. Chrome is quiet. Color is typed. Motion is the signal itself.

This guide is the *why* and the *feel* — follow it when adding nodes, panels, or a port to another toolkit.

---

## The feeling in one sentence

A dark navy workbench with cable languages in cyan, magenta, amber, and purple, nodes that read as instruments, and copy that sounds like a technician talking to the machine.

If you squint, you should see: **black field → colored title bars → cyan/magenta/amber/purple threads → almost nothing else**.

---

## Principles

1. **The canvas is the stage.** Menu, HUD, and status exist only to stay out of the way. They are darker and smaller than the graph.
2. **Cable accents, used as grammar.** Cyan is signal, magenta is color, amber is gate, purple is work. Git reuses cyan. Wildcard and poll reuse amber. Do not invent another accent for decoration. Identity hues on node title bars are allowed; they are *costume*, not a new language.
3. **Near-black, never pure black, never charcoal-gray.** The field is ink navy (`#0A0C12`). True black is the void around a mis-sized window — it reads as a bug.
4. **Live, not ornamental.** Signal, gate, git, and pulse cables change brightness with the value they carry. Color cables are the payload RGB. Plots and drawlists move. Static neon is the wrong idea. WORK is the exception: it addresses a sink and stays at full `WORK`.
5. **Quiet type, loud nouns.** Body copy is lowercase and short. Brand, node titles, and pin *types* get the emphasis.
6. **Round just enough.** 4px on controls, 7px on nodes. This is milled aluminum, not a phone UI and not CAD wireframe.
7. **No glow on chrome.** Bloom, halos, and stacked translucent circles belong *inside* STAGE (and similar viewports). Windows, buttons, and menus stay flat.

---

## Palette

All UI color is RGBA 0–255. Hex below is the same RGB.

### Surfaces

| Token | RGB | Hex | Role |
|---|---|---|---|
| `INK` | `10, 12, 18` | `#0A0C12` | Window, child, app ground |
| Grid background | `8, 9, 14` | `#08090E` | Node editor field — a hair darker than ink |
| `NODE_BG` | `16, 18, 26` | `#10121A` | Node body |
| Menu / title / minimap | `8, 10, 16` | `#080A10` | Chrome that should recede |
| Frame | `22, 26, 36` | `#161A24` | Inputs, combos, sliders |
| Button | `28, 34, 48` | `#1C2230` | Idle controls |
| Popup | `14, 16, 24` @ 250 | `#0E1018` | Menus, floating panels |
| Plot / cinema well | `8, 10, 16` | `#080A10` | Recessed instrument faces |

Hover and press only *lift* the same navy. Do not jump to a different hue family.

| State | RGB | Hex |
|---|---|---|
| Frame hovered | `32, 40, 56` | `#202838` |
| Frame active | `40, 52, 72` | `#283448` |
| Button hovered | `44, 62, 84` | `#2C3E54` |
| Button active | `20, 140, 160` | `#148CA0` |
| Node hovered | `20, 22, 32` | `#141620` |
| Node selected | `24, 26, 38` | `#181A26` |
| Header hovered | `44, 58, 82` | `#2C3A52` |

### Ink on paper

| Token | RGB | Hex | Role |
|---|---|---|---|
| `PAPER` | `228, 232, 240` | `#E4E8F0` | Primary text — cool, not white |
| `MUTED` | `140, 150, 168` | `#8C96A8` | Captions, HUD stats, secondary labels |
| Hint | `90, 98, 114` | `#5A6272` | Bottom keymap — one step quieter than muted |
| Border / separator / grid | `36, 42, 58` | `#242A3A` | Hairlines |
| Grid line | `26, 30, 42` | `#1A1E2A` | Fine graph paper |
| Grid primary | `42, 50, 70` | `#2A3246` | Slightly stronger every N lines |

`PAPER` is never `#FFFFFF`. White is reserved for *events*: selected cables, gate flashes, bloom rims.

### Cable languages

These are the only saturated colors on pins and cables. They appear on pins, pin labels, and live cables. Slider grabs and check marks stay `SIGNAL`.

| Kind | Token | RGB | Hex | Shape |
|---|---|---|---|---|
| Continuous value | `SIGNAL` | `64, 220, 255` | `#40DCFF` | Filled circle |
| RGB payload | `COLOR` | `232, 92, 196` | `#E85CC4` | Filled triangle |
| Binary trigger | `GATE` | `255, 186, 72` | `#FFBA48` | Filled square |
| Addressing | `WORK` | `176, 96, 255` | `#B060FF` | Hollow circle |

Git reuses `SIGNAL` (hollow square). Wildcard and poll reuse `GATE`.

Hover a pin or cable by scaling RGB × 1.20–1.25, not by swapping hue.

Idle (no energy) cables are the same hue at ~0.28–0.35 brightness. Live cables mix toward the full token. Gates snap; signals interpolate. Color cables *are* the payload RGB.

Selected cable: `#FFFFFF`. That is the one time a cable leaves its type color.

### Status

Success, failure, pending, and warning share one palette. It lives in `samdesk_contracts.chrome` as `STATUS_SUCCESS`, `STATUS_FAILURE`, `STATUS_PENDING`, and `STATUS_WARNING`. `STATUS_OK`, `STATUS_FAIL`, `STATUS_LIVE`, and `STATUS_WARN` are those same four colors. Import them. Do not restate the RGB values in a node or panel.

| Meaning | Color | Token | RGB | Hex | Also |
|---|---|---|---|---|---|
| Success | Green | `GREEN` | `72, 220, 148` | `#48DC94` | `STATUS_SUCCESS`, `STATUS_OK` |
| Failure | Red | `CHERRY` | `248, 92, 112` | `#F85C70` | `STATUS_FAILURE`, `STATUS_FAIL` |
| Pending | Blue | `BLUE` | `72, 148, 250` | `#4894FA` | `STATUS_PENDING`, `STATUS_LIVE` |
| Warning | Orange | `ORANGE` | `255, 138, 46` | `#FF8A2E` | `STATUS_WARNING`, `STATUS_WARN` |

`STATUS_COLORS` maps `"success"`, `"failure"`, `"pending"`, and `"warning"` onto that table. Idle, before a result, stays `MUTED` (`STATUS_OFF`). Cable accents stay on pins and links. Do not use stock `#FF0000` / `#00FF00`.

### Node identity (costume, not grammar)

Each node gets a title-bar and outline in one family. Hover/selected title is a brighter sibling of the same hue. Body stays `NODE_BG`.

| Node | Title | Hex | Hover | Hex | Reads as |
|---|---|---|---|---|---|
| PULSE | `18, 92, 110` | `#125C6E` | `28, 130, 150` | `#1C8296` | Source / teal, cousin of signal |
| CHROMA | `112, 36, 92` | `#70245C` | `168, 58, 132` | `#A83A84` | Alchemy / magenta, cousin of color |
| STAGE | `36, 48, 118` | `#243076` | `72, 92, 190` | `#485CBE` | Cinema / indigo |

A new node should pick a dark, slightly desaturated title in a hue that *hints* at its job, then a hover ~1.4–1.6× brighter in the same hue. Do not use full `SIGNAL` / `COLOR` / `GATE` / `WORK` as a title bar — those colors are for pins and cables.

### Sliders

| State | Face | Hex |
|---|---|---|
| Slider grab | `SIGNAL` | `#40DCFF` |
| Slider grab active | `180, 245, 255` | `#B4F5FF` |

### Selection and minimap

Box-select and minimap outline reuse `SIGNAL` at low alpha: fill `28`, outline `160–170`, minimap canvas fill `40`. Minimap node bodies are muted navy (`40, 48, 68`), links stay `SIGNAL`. The minimap is a ghost of the graph, not a second UI.

---

## Material

Think **anodized instrument panel in a dark room**.

- Surfaces are opaque, flat, slightly cool.
- Borders are 1–1.4px `#242A3A` or the node’s title color. Never a glow stroke on a window.
- Depth comes from *value steps* (ink → node → frame → paper), not shadows.
- Recessed wells (plots, STAGE drawlist, CHROMA swatch) sit one step darker than the node body, with a thin cool rim.
- Rounding: **4** on frames and cinema wells, **7** on node corners, **3** on slider grabs. Knobs and pills may go slightly more circular; windows themselves are **0** (flush with the viewport).

Forbidden materials: glassmorphism, drop shadows, gradients on chrome, rainbow borders, pure black fills, warm gray “dark mode,” macOS vibrancy.

Inside a *viewport* (STAGE), you may stack translucent circles and fat low-alpha strokes to fake bloom. That glow is a drawing, not a window style.

---

## Typography

### Faces

Prefer a humanist sans already on the machine: **Segoe UI** (Windows), **DejaVu Sans** / Liberation Sans (Linux). Override with `AETHER_FONT` / `AETHER_FONT_BOLD`. Do not mix a display serif or a coding ligature font into the graph.

### Scale (at zoom 1)

| Role | Size | Weight | Color |
|---|---|---|---|
| Brand `AETHER` | 18px | Bold | `PAPER` |
| Body / node labels | 16px | Regular | `PAPER` |
| Captions, HUD, pin names | 16px | Regular | `MUTED` or type color |
| Keymap strip | 16px | Regular | hint `#5A6272` |

Zoom rebuilds node fonts in 1px steps from 8–40 (`round(16 * zoom)`). Chrome (brand, menus, status) stays 16/18. The graph scales; the HUD does not.

### Texture

- Node titles: `  PULSE` — leading spaces, **ALL CAPS**, one word.
- Captions under the title: `01   source` — index, wide gap, lowercase role. Same for `02   alchemy`, `03   cinema`.
- Pin labels: lowercase, colored as their kind, padded with spaces so columns line up (`signal    `, `gate      `).
- Stats: `5 cables    23 fps    t 71.6s    100%` — extra spaces as gutters, no punctuation clutter, `t` as a unit prefix.
- Telemetry: fixed-feeling columns, node name ALL CAPS, then values. `GATE` when on, `off` / `····` when off.

Do not title-case UI chrome (`Infinite Canvas`). The subtitle is `infinite canvas`.

---

## Layout: chrome vs canvas

```
┌ menu bar (Graph, View) ─────────────────────────────────────┐
│ AETHER  infinite canvas                              stats │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│                        node graph                           │
│                        (the product)                        │
│                                              [telemetry]    │
│                                              [minimap]      │
├─────────────────────────────────────────────────────────────┤
│ status note                         keymap (whisper)        │
└─────────────────────────────────────────────────────────────┘
```

Reservations used by the app: **80px** top chrome, **40px** bottom chrome. The editor host is borderless and swallows the rest. On a filled display the viewport is undecorated and flush to `(0, 0)` — letterboxing against true black is a layout failure, not a frame.

Telemetry floats at the top-right (`viewport width - 330`, y ≈ 72), 300×250, no collapse. It is a readout, not a control surface. Help is a larger sibling (520×460), hidden until F1.

Minimap: bottom-right of the editor, same navy as chrome, cyan ghost outline.

---

## The grid

- Spacing **28px**.
- Fine lines `#1A1E2A`, primary `#2A3246`, field `#08090E`.
- The grid should almost disappear until you pan. If you notice the grid before the cables, it is too bright.

---

## Nodes as instruments

A node is a small device on the bench:

1. Colored title bar + matching 1.4px outline (identity).
2. One muted caption line (index + role).
3. Inputs on the left, outputs on the right, static guts in the middle.
4. Controls in a single narrow column: combo → sliders/knobs → preview → pins.
5. Previews are part of the instrument (sparkline, swatch, plot, cinema), not cards inside cards.

Control widths cluster around **160 / 170 / 216 / 220 / 320**. Sparkline 216×36; CHROMA swatch 216×22; STAGE plot 320×92 and cinema 320×210. Repeat these numbers. Random widths make the bench look like a form.

Item spacing **8×5**, node padding **10×8**, frame padding **4×3**.

Checkboxes and knobs sit on the navy body with no extra well. The only recessed faces are plots, drawlists, and the color swatch.

### Pin grammar

| Kind | Shape | Label color |
|---|---|---|
| signal | filled circle | `SIGNAL` |
| color | filled triangle | `COLOR` |
| gate | filled square | `GATE` |
| work | hollow circle | `WORK` |
| git | hollow square | `SIGNAL` |
| wildcard | hollow triangle | `GATE` (method trigger; reuses gate) |
| poll | hollow circle | `GATE` (polls a remote; same accent as wildcard) |

Pin radius ~6.5, hover ~12, offset 4. Shape plus color is the type key — do not also badge with icons. Work and poll are both hollow circles; purple is work, amber is poll. Mismatched kinds refuse to connect; the status line explains why. A wildcard source may feed a poll sink. A poll source does not feed a wildcard sink.

---

## Cables

Cables are the most visible design element. Treat them as the brand.

- Thickness **2.6px**, anti-aliased, ~0.15 segments per length (smooth Bézier, not polylines).
- Color follows kind, then *energy*:
  - **signal** — mix `SIGNAL × 0.35` → full `SIGNAL` by magnitude (`0.25 + 0.75 * |v|`)
  - **gate** — mix `GATE × 0.28` → full `GATE` when value > 0.5
  - **color** — the actual RGB on the wire, full alpha
  - **work** — full `WORK`. Addressing has no magnitude
  - **git** — mix `SIGNAL × 0.32` → full `SIGNAL` when the URL is non-empty
  - **wildcard / poll** — mix `GATE × 0.32` → full `GATE` by pulse magnitude
- Hover: RGB × 1.25. Selected: white.
- One input, many outputs. Crossing is fine; spaghetti is the look of a patch, not a problem to “fix” with orthogonal routing.

Do not draw arrows, do not animate dashes, do not particle-trace along the path. The brightness *is* the animation.

---

## Motion

The clock runs unless PAUSED. Every frame:

- Node `evaluate()` writes pins.
- Cables are repainted from those values.
- Sparklines, plots, swatches, and STAGE particles advance.

Motion language inside viewports:

- Orbits: thin ellipses + small discs with a larger, ~28-alpha disc behind them (bloom).
- Barrage / ripples / EQ: same trick — a fat dim copy under a bright core.
- Gate on: a 1.5px white rectangle around the cinema, alpha 50; orbits add a white ring.

Trail is a dark translucent wash (`fade = 18 + trail * 40`), not a motion-blur filter.

FPS in the HUD is informational. Do not add spinner chrome.

---

## Voice

Write like a patch bay, not like a settings app.

**Do**

- Short fragments: `Nodes on this canvas. Typed cables. One living graph.`
- Physical verbs: seated, unplugged, cut, twist, watch, blocked, rewire.
- Middots for parallel facts: `middle-drag pan  ·  wheel zoom`
- Em dash for consequence: `demo patch seated — twist PULSE and watch STAGE`
- Arrows for direction: `linked  pulse.signal  →  chroma.drive`
- Node names in CAPS, roles in lowercase.

**Don't**

- Title Case Labels For Everything
- Marketing: “powerful,” “seamless,” “next-gen”
- Emoji, icons-as-personality, exclamation points
- Error dialogs. Failures go to the status line: `error — node pulse failed  (see logs)`
- Full stops in HUD stats

Status line is present tense and specific. `blocked — color cannot feed a signal pin` beats `Invalid connection`.

Help blurbs: two short lines, what it *is*, then what you *patch*. `Oscillator. Pick a waveform, twist frequency / amplitude.`

---

## HUD and menus

Top row, left to right: brand, muted subtitle, stats. Spacers ~16–18px. Nothing is centered. Nothing is right-aligned except the floating telemetry window.

Menus stay ordinary: `Graph`, `View`. Items may include a shortcut in the label with two spaces: `Pause / resume  (Space)`.

Bottom left: last note in `MUTED`. Bottom right-ish: keymap in hint gray. Separators above and below the editor are the same hairline as the rest of the chrome.

---

## Plots, swatches, cinema

- Plot chrome off: no title, no menus, no box select, no mouse pos, no inputs. X ticks off; Y grid on, no labels. Line color `SIGNAL`. Background `#080A10`. Border `#1E2432`.
- Sparkline: same family, overlay word `live` in the plot, 36px tall.
- Swatch: filled with the output color, rim `(255, 255, 255, 30)`, rounding ~3.
- Cinema well: fill `#06080E`, inner wash `#080A10` at trail alpha, rim `(40, 48, 64, 90)`, rounding 4. Drawings may use the patched RGB plus `shift_hue` for siblings. White appears only as a 25–60 alpha rim on discs, or a gate flash.

Unconnected color inputs fall back to a dead slate `(90, 100, 120)` — obviously “off,” not a second magenta.

---

## Building a node UI

Build every node front-end with `samdesk_contracts.layout`. The golden node is `source/Nodes/Git/git_app.py`; copy it, not an older node.

- Widths come from the tokens (`W_XS` … `W_XL`). The one exception is the single `FLEX` cell of a `list_row`, sized by `fit_width` from other tokens.
- Never use `width=-1`, and never compute a width from the panel or node width.
- Bind `layout.node_body_theme()` on the body. Do not build a private padding or spacing theme.
- Lists are `list_well(rows=N)` of `list_row`s: the height comes from the row count, not from leftover space.
- Build inside `with LayoutScope():`. Return `scope.zoomable_items()` from `zoomable_items()` and attach `scope.apply_zoom`.
- Every interactive item gets `tooltip=`. On-node text stays short.
- After any front-end change, run `python scripts/node_preview.py <name>` for every state at 1x and 2x, read each PNG, and walk the checklist below (see `.cursor/skills/visual-qa`, node mode). `pytest -m canvas tests/test_node_layout.py` checks the measurable half.

A node may keep a `layout.spec.md` next to `layout.png` that lists each element's width token and row height.

### Pre-ship checklist (against the PNGs)

- [ ] Nothing stretches past its content
- [ ] No gap bigger than one row height (`ROW_H`)
- [ ] No text is truncated; full text lives in a tooltip
- [ ] Every width is from the token set
- [ ] The header is padded
- [ ] Everything scales cleanly at 2x

---

## How to add a node without breaking the feel

1. Subclass `Node`. Set `title` to `  NAME` (leading spaces, CAPS). Set `caption` to `0N   role`.
2. Pick `title_color` / `hover_color` as a dark/bright pair in one hue. Set `help_color` to a readable cousin of that hue, or to the pin type the node is “about.”
3. Bind the shared node theme (body `NODE_BG`, outline = title).
4. Pins through `self.pin(...)`. Label text in the kind color. Inputs first, then guts, then outputs.
5. Guts: one combo or a few sliders, then one living preview if the node has state worth seeing.
6. Widths from the existing cluster. Register them in `zoomable_items()`.
7. Telemetry: `NAME     key values` with wide spaces.
8. Help blurb: two lines, no marketing.

If the node does not need a new hue, reuse PULSE teal / CHROMA magenta / STAGE indigo rather than adding a fourth costume.

---

## Porting the feel (any toolkit)

Replicate this stack in order. Skipping a layer is how ports go generic-dark.

1. **Field** `#08090E` with 28px grid `#1A1E2A`.
2. **Typography** 16/18 humanist sans, `PAPER` / `MUTED`.
3. **Cable colors** (`SIGNAL`, `COLOR`, `GATE`, `WORK`) on pins, labels, and cables. Git reuses `SIGNAL`. Wildcard and poll reuse `GATE`. Success is `GREEN`, failure is `CHERRY`; those two stay off the cables.
4. **Node bodies** `#10121A` with 7px corners and a title-colored outline.
5. **Bézier cables** 2.6px, energy-driven brightness, white only when selected.
6. **Flat chrome**, 4px controls, 0px app window, no shadow.
7. **A status line** that talks like a patch bay.
8. **One thing that moves** because the graph is running (cable brightness is enough).

Anti-alias lines and fills. Jagged cables destroy the look.

---

## Anti-patterns (the look dies when…)

- Accent colors used as backgrounds for whole panels
- A saturated color beyond the cable tokens and the outcome lamps (`GREEN`, `CHERRY`), or purple used as decoration
- White body text, or gray body text on gray
- Centered dashboards, card grids, hero numbers
- Drop shadows, gradients, glass, inner glows on windows
- Icon fonts in the HUD
- Orthogonal “metro map” cables
- Thick 4px+ borders, or 0-radius nodes next to 16-radius buttons
- Letterboxed black bars around the canvas
- Title Case chrome and sentence-long button labels
- Paused-state red, error toasts, badge counts
- Making the minimap or telemetry more interesting than the graph

---

## Copy deck (canonical phrases)

Reuse these rhythms; don’t paraphrase into corporate.

- `infinite canvas`
- `drag a pin · cables are typed`
- `demo patch seated — twist PULSE and watch STAGE`
- `canvas unplugged`
- `cable cut`
- `blocked — connect an output to an input`
- `middle-drag pan  ·  wheel zoom  ·  ctrl-click a cable to cut  ·  del selected cables`
- `Space  pause    wheel  zoom    Del  cut selected cables    F1  this panel`
- `Nodes on this canvas. Typed cables. One living graph.`

---

## Token checklist for a new surface

Before shipping a panel, confirm:

- [ ] Background is `INK` or darker grid, not `#000000` and not `#1E1E1E`
- [ ] Text is `PAPER` or `MUTED`; saturated color only on typed things
- [ ] Corners 0 (window) / 4 (control) / 7 (node)
- [ ] No shadow, no gradient
- [ ] If it sits on the graph, it is smaller and quieter than the nodes
- [ ] Any motion is data, not decoration
- [ ] Labels are lowercase except brand and node titles
