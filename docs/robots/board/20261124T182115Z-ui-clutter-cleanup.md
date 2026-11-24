# UI clutter cleanup

## Issue

The canvas drew labels the operator does not use. A white nickname floated above some nodes. Every node drew an index caption (`01   gate`, `07   who`) under the title. The catalog had a `machine` subheading between `nodes` and `modules`. The top bar said `infinite canvas` and held the graph combo, browse button, save, name field, save as, and delete. The Issue Selector output ring was a column (`MUX` 112) beside the ticket list. `IssueSelector/layout.png` draws that ring about one control tall, on the header row, with the list full width underneath.

## Change

- Nicknames stay on the member and in the graph file. `DisplayEngine` no longer paints them, and `fit_view` no longer reserves a band above the graph for that label.
- The index caption stays on `NodeCostume` (tests and `snug_face_width` still read it) and is not drawn. Native nodes no longer open with an empty static attribute for that row. `PollBoard._seat_poll_pin` compares child ids: Dear PyGui returns integers, and moving WHEN before itself crashes once the caption is not the first child.
- The catalog is two headings, `nodes` then `modules`. Machine specs and cloud specs share the nodes grid. There is no kind subheading.
- The window title is `SAMDESK`. The graph toolbar is gone. The Graph menu, next to View, is New Graph, Open Graph… (the file dialog), a Graphs submenu with a check on the open graph, Save (Ctrl+S), Save As… (a name dialog), and Delete Graph. Clear cables, Minimap, and Quit stay where they were. No new hotkeys.
- `MUX` is 26, with the marks and the selection halo scaled to fit that body. Issue Selector seats the ring on the label row and deletes the static attribute the ring was built in. A hidden attribute still took a row under the list. Issue Selector's node theme uses vertical item spacing 0 so the output-pin attributes do not leave a strip under the list. Other nodes keep spacing 5.

## Notes

`docs/robots/ROBOTS.md` still names the graph combo as the `blocks_pointer` example. That combo is gone. Do not edit `ROBOTS.md` except on a synthesis task.

`samdesk_engine.mcp.arrange` still leaves a row gap between stacked nodes. The nickname label is not why. The gap was left as it was.

`NodeCostume.caption` is still the string `01   gate`. A future agent that draws `{hosted}::caption` puts the row back.

The edge pins are still node attributes. They sit on the node edge. The ring is the switch. `layout.spec.md` records `MUX` 26 on the header row.
