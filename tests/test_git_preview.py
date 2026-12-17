"""Git preview fixtures keep the lamp color they paint."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest

from gh_access_app import COLOR_ERR, COLOR_OK, GhAccessNode, _LIVE, preview_fixtures


@pytest.mark.canvas
def test_preview_fixture_keeps_its_color_when_a_poll_lands_late() -> None:
    """A GitHub call can outlive the fixture's join and queue another color."""
    tag = "preview::git"
    node = None
    dpg.create_context()
    try:
        with dpg.window():
            with dpg.drawlist(width=16, height=22):
                dpg.draw_circle((8, 11), 6, tag=f"{tag}::conn_light", color=(0, 0, 0, 255))
        node = GhAccessNode()
        node._root_tag = tag
        _LIVE[tag] = node
        feed = preview_fixtures("one")["feed"]
        feed(tag)
        node._ui_queue.put(("conn", COLOR_ERR))
        node._drain_ui_queue()
        assert tuple(dpg.get_item_user_data(f"{tag}::conn_light")) == COLOR_OK
        assert node._lamp_locked
    finally:
        if node is not None:
            node.shutdown()
        dpg.destroy_context()
