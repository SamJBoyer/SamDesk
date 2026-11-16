# Capture into Save

## Issue

Saving a graph wrote members and cables, and left live node parameters on the widgets. A separate Capture control was what copied those parameters into the file. Ctrl+S did nothing.

## Change

`DisplayEngine.save_graph` and `save_graph_as` call `GraphModel.capture_parameters` before they write, so Save and Save As store the live parameters along with the cables. The Capture button and the Graph menu item are gone. The save status line counts parameters when the graph has any.

Ctrl+S saves the open graph through that same path. The chord lives in `samdesk_canvas/hotkeys.py`. The file explorer handles it. The Graph menu shows `Ctrl+S` on Save (a label only; Dear PyGui does not bind it). The status keymap includes `ctrl+s save`. A plain S does not save. Ctrl+S still saves while a field is focused, because that field's value is part of what save stores.

## Notes

`GraphModel.capture_parameters` is still the reader. `DisplayEngine.capture_parameters` is gone. Shutdown save goes through `save_graph`, so closing the canvas stores live parameters too. Internal writes (`add_samdesk_node`, delete, module drop) still call `GraphModel.save` directly and do not read widgets first.
