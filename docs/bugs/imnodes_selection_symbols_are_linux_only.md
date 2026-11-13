# ImNodes selection helpers look up Linux-mangled symbols, so they do nothing on Windows

Found 2026-11-13 in a read-only sweep. Deferred: selection ownership belongs
in the canvas restructure; patching the symbol names would keep a fragile
design.

## What goes wrong

`source/canvas/engine/node_select.py` reaches into Dear PyGui's bundled ImNodes
with `ctypes`. `_bind` loads the `_dearpygui` extension as a shared library and
resolves Itanium-mangled C++ names (`_ZN7ImNodes17GetCurrentContextEv`,
`_ZN7ImNodes18ClearNodeSelectionEv`, `_ZN7ImNodes10SelectNodeEi`,
`_ZN7ImNodes10SelectLinkEi`, `_ZN7ImNodes14IsNodeSelectedEi`,
`_ZN7ImNodes14IsLinkSelectedEi`; `node_select.py:216-241`).
`_screen_api` does the same for `GetNodeScreenSpacePos` and
`GetNodeDimensions` (`node_select.py:495-512`). Those names exist in the Linux
`.so`. On Windows the extension is `_dearpygui.pyd` built with MSVC, which
neither mangles that way nor exports ImNodes functions at all.

Checked on this host (`.venv`, Dear PyGui 2.3.1): `ctypes.CDLL(_dearpygui.pyd)`
resolves `PyInit__dearpygui` and raises `AttributeError` for
`_ZN7ImNodes17GetCurrentContextEv` and `_ZN7ImNodes10SelectNodeEi`.

Every caller wraps the lookup in `except Exception`, logs once at debug level
(`_warn_once`, `node_select.py:249-254`), and returns `False` / `None`. It
fails closed and silently:

- `replace_node_selection` returns `False` and selects nothing
  (`node_select.py:427-452`).
- `select_cables_for_nodes` does nothing (`455-`).
- `border_rect` / `visual_screen_rect` return `None`, so
  `DisplayEngine._draw_selection_rings` draws no ring
  (`source/canvas/engine/display_engine.py:671-700`, `border_rect` at `694`).
- `DisplayEngine.select_member` and `select_in_rect` call
  `replace_node_selection` (`display_engine.py:591-613`), so they are
  no-ops.

Interactive selection by ImNodes itself still works, because that is native.
What degrades on the Windows desktop: the drag-box extension that adds nodes
ImNodes missed and the cables on a multi-node selection
(`_extend_drag_selection`), the signal-colored selection ring, and any
selection set from code.

## Related: three canvas tests fail on Windows and pass under Xvfb

Observed by the owner; not re-run for this note. By reading, all three go
through the helpers above:

- `tests/test_canvas_harness.py::test_delete_key_removes_the_member_from_the_model`
  calls `driver.close()`, which is `board.select_member(...)` then
  `board.on_key_press(None, mvKey_Delete)`
  (`source/contracts/samdesk_contracts/testing/driver.py:201-205`).
  `select_member` -> `replace_node_selection` -> `False`, so
  `dpg.get_selected_nodes` is empty and `delete_selected` returns early
  (`display_engine.py:240-247`).
- `tests/test_selection.py::test_drag_box_selects_covered_nodes_and_their_cables`
  calls `board.select_in_rect(...)` and then asserts the selection
  (`test_selection.py:35-86`).
- `tests/test_selection.py::test_backspace_deletes_a_selected_node_but_not_while_typing`
  calls `board.select_member(...)` and expects the later Backspace to delete
  (`test_selection.py:88-106`).

That matches the symptoms: nothing is selected, so nothing is deleted. It is
very likely the same cause. The way to confirm is to run those three on
Windows with `node_select._warn_once` set to log at warning, or to assert
`replace_node_selection(...)` is `True` inside each test.

## Trigger

Open the canvas on the Windows host (not the container) and box-select two
cabled nodes, or run the three tests above.

## Impact

Selection behavior differs between the container (what the operator uses) and
the Windows host (where developers run tests), and the difference is hidden
behind a debug log. Windows runs cannot cover the selection and delete paths.
The code also depends on private ImNodes struct strides and pool offsets
(`_NODE_STRIDE`, `_POOL`, `_PIN_STRIDE`), while `requirements.txt` only says
`dearpygui>=2.0`; a Dear PyGui upgrade can change the layout. `_read_layout`
bails out when its sanity checks fail, which hides that too.

## Direction for the refactor

- Own selection in the engine: a `selected_members` set on `DisplayEngine`
  fed by clicks and the drag box (which the engine already measures), with the
  ring and the Delete path reading that set instead of ImNodes internals.
  Keep `dpg.get_selected_nodes` only as an input hint. Then `ctypes` goes away
  and the behavior is identical on both platforms.
- If ImNodes access stays, pin Dear PyGui exactly, resolve symbols per
  platform, and fail loudly (a startup log line) when they cannot be found.
- Until then, make the three tests `skipif(sys.platform == "win32")` with that
  reason, or drive them through the engine's own selection, so a Windows run
  is not red for a known cause.
