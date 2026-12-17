# SamDesk visual language

SamDesk keeps its graph protocol, Supervisor, and nodes. The *look* is Aether:
a night studio instrument, not a daytime dashboard.

The graph is the product. Chrome is quiet. Color is typed. Source of tokens:
`samdesk_contracts.chrome` and `engine/theme.py`.

## The feeling in one sentence

A dark navy workbench with three living identities — gate, factory, review —
nodes that read as instruments, and copy that sounds like a technician talking
to the machine.

If you squint: **black field → colored title bars → cyan / magenta / amber
accents, and purple work cables → almost nothing else**.

## Principles

1. **The canvas is the stage.** Menu, HUD, catalog, and supervisor exist only
   to stay out of the way. They are darker and smaller than the graph.
2. **Accents, used as grammar.** Cyan (`SIGNAL`) is live / factory.
   Magenta (`COLOR`) is review. Amber (`GATE`) is a human gate. Purple (`WORK`)
   is a WORK cable, not a title and not decoration. Gh cables stay `SIGNAL`.
   When stays `GATE`. Status lamps use the shared palette:
   `GREEN` success, `CHERRY` failure (red), `BLUE` pending, `ORANGE` warning.
   Identity hues on node title bars are costume.
3. **Near-black, never pure black, never charcoal-gray.** The field is ink navy
   (`#0A0C12`). True black is the void around a mis-sized window — it reads as
   a bug.
4. **Quiet type, loud nouns.** Body copy is lowercase and short. Brand, node
   titles, and typed words get the emphasis.
5. **Round just enough.** 4px on controls, 7px on nodes. Milled aluminum, not a
   phone UI.
6. **No glow on chrome.** Windows, buttons, and menus stay flat.

## Palette

Surfaces: `INK` `#0A0C12`, grid `#08090E`, `NODE_BG` `#10121A`, chrome `#080A10`.
Text: `PAPER` `#E4E8F0`, `MUTED` `#8C96A8`, hint `#5A6272`. Hairline `#242A3A`.

| Kind | Token | Hex | Used for |
|---|---|---|---|
| live / factory | `SIGNAL` | `#40DCFF` | factory identity, folder cables |
| color | `COLOR` | `#E85CC4` | color cables |
| gate | `GATE` | `#FFBA48` | human-gate costume, when cables |
| work | `WORK` | `#B060FF` | WORK pins and cables |
| success | `GREEN` | `#48DC94` | ok lamps, connected, saved |
| failure | `CHERRY` | `#F85C70` | errors, failed lamps, unreachable |
| pending | `BLUE` | `#4894FA` | in progress, filing, dispatched |
| warning | `ORANGE` | `#FF8A2E` | caution, waiting on a person |

Status indicators use the success, failure, pending, and warning rows, from `samdesk_contracts.chrome`
(`STATUS_SUCCESS` / `STATUS_FAILURE` / `STATUS_PENDING` / `STATUS_WARNING`,
and the older names `STATUS_OK` / `STATUS_FAIL` / `STATUS_LIVE` /
`STATUS_WARN`). Idle, before a result, is `MUTED`. The bottom status line
uses green for `ok` and orange for `warn`.

## Node costumes

| Node | Title | Caption | Title hue |
|---|---|---|---|
| Pulse | `  PULSE` | `06   timer` | red |
| Issue Selector | `  ISSUE SELECTOR` | `01   gate` | orange |
| CursorCloudFactory | `  CURSOR CLOUD FACTORY` | `02   factory` | purple |
| CursorRemoteFactory | `  CURSOR REMOTE FACTORY` | `09   machine` | purple |
| Merge Resolver | `  MERGE RESOLVER` | `03   merge` | orange |
| GH Access Node | `  GH ACCESS NODE` | `05   remote` | blue |
| IssueBuilder | `  ISSUEBUILDER` | `10   issue` | blue |
| Folder | `  FOLDER` | `11   local` | olive |

Cursor Cloud Factory and Cursor Remote Factory share a purple ring. Issue Selector and Merge Resolver share an orange ring. GH Access Node and IssueBuilder fill the catalog tile blue. Pulse fills it red. Folder stays olive. A class shares one dark title and one bright hover.

Native `dpg.node` title bar carries the name. Do not double-add a title inside
the FE, and do not draw the caption index under the title. Delete removes the
selected member. A selected node lifts its title toward paper, tints the body,
and draws a signal outline. Nicknames are stored on the graph and are not painted.

## Layout

```
┌ Graph  View ────────────────────────────────────────────────┐
│ SAMDESK                                                      │
├──────────┬─────────────────────────────────────┬─────────────┤
│ catalog  │           node graph                │ supervisor  │
│ nodes    │                                     │             │
│ modules  │                                     │             │
├──────────┴─────────────────────────────────────┴─────────────┤
│ status note                    del selected  ·  wheel zoom  ·  drag catalog │
└──────────────────────────────────────────────────────────────┘
```

Graph holds New Graph, Open Graph…, the Graphs list, Save, Save As…, and
Delete Graph. The catalog has two headings, nodes and modules.

Reservations: **80px** top chrome, **40px** bottom chrome. On a filled display
the viewport is undecorated and flush to `(0, 0)`. Letterboxing against true
black is a layout failure.

## Voice

- `del selected  ·  wheel zoom  ·  drag catalog onto the graph`
- `ctrl+s save`
- `N nodes seated`
- `blocked — …` / `error — …  (see logs)`

Do not Title Case chrome. Do not add verbose function explanations on the
board. Allocate list space as rows populate (two slots to start).

## Porting a new node

1. Register a costume in `samdesk_contracts.chrome` (dark/bright pair in one hue).
2. Build into the host content parent only (unless `FeSpec.native_graph` — then pins go on the hosted node).
3. Use `PAPER` / `MUTED` / typed colors. Ticket rows sit on `NODE_BG`.
4. Keep widget tags stable — tests address them.
