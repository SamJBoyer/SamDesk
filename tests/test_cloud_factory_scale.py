"""Cloud Factory board scales with the graph and keeps its controls intact."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from cloud_factory_frontend.app import (
    ABORT_H,
    LAMP,
    TICKET_H,
    OrderRow,
    _LIVE,
)
from megadesk_contracts.zoom import scaled_size, snap_style

pytestmark = pytest.mark.canvas


def _set_zoom(harness, zoom: float) -> None:
    harness.engine.zoom = zoom
    harness.engine.cables.zoom = zoom
    for member in harness.model.members.values():
        harness.engine.apply_member_view(member)
    harness.engine.cables.apply_zoom_hooks(zoom)


def _cfg(tag: str) -> dict:
    return dpg.get_item_configuration(tag)


def _seed_ticket(driver) -> None:
    fe = _LIVE[driver.tag_prefix]
    fe._orders = [OrderRow("ord-1", "Document the pump", "")]
    fe._ensure_ticket("queue", "ord-1", "Document the pump", "")


def _assert_factory(factory, zoom: float) -> None:
    content = _cfg(factory.content_tag)
    queue = _cfg(factory.tag("queue_list"))
    live = _cfg(factory.tag("live_list"))
    lamp = _cfg(factory.tag("error_lamp_dl"))
    abort = _cfg(factory.tag("abort_btn"))
    reject = _cfg(factory.tag("reject_btn"))
    row = _cfg(factory.tag("queue_row_ord-1"))
    title = _cfg(factory.tag("queue_title_ord-1"))

    assert queue["width"] == live["width"] == abort["width"] == reject["width"]
    assert queue["height"] == live["height"]
    assert abort["height"] == reject["height"] == scaled_size(ABORT_H, zoom)
    assert lamp["width"] == lamp["height"] == scaled_size(LAMP, zoom)
    assert row["height"] == scaled_size(TICKET_H, zoom)
    assert title["height"] < row["height"]
    assert title["width"] < queue["width"]
    assert lamp["width"] + queue["width"] + live["width"] <= content["width"]
    assert queue["height"] + abort["height"] < content["height"]
    assert queue["height"] >= row["height"]

    queue_y = dpg.get_item_pos(factory.tag("queue_list"))[1]
    live_y = dpg.get_item_pos(factory.tag("live_list"))[1]
    assert abs(queue_y - live_y) <= 1

    fe = _LIVE[factory.tag_prefix]
    paddings = [
        dpg.get_value(item)
        for item, x, y in fe._style_zoom
        if y is not None and x == 6.0 and y == 4.0
    ]
    assert paddings
    assert paddings[0][0] == snap_style(6 * zoom, 6)
    assert paddings[0][1] == snap_style(4 * zoom, 4)


def test_factory_board_scales_without_collapsing(harness) -> None:
    factory = harness.drop("cloud_factory")
    remote = harness.drop("cloud_remote")
    _seed_ticket(factory)

    for zoom in (0.4, 0.5, 1.0, 1.6):
        _set_zoom(harness, zoom)
        _assert_factory(factory, zoom)

        content = _cfg(remote.content_tag)
        queue = _cfg(remote.tag("queue_list"))
        live = _cfg(remote.tag("live_list"))
        combo = _cfg(remote.tag("remote_combo"))
        assert queue["width"] == live["width"]
        assert queue["width"] * 2 <= content["width"]
        assert queue["height"] > 1
        assert combo["width"] <= content["width"]
        assert abs(
            dpg.get_item_pos(remote.tag("queue_list"))[1]
            - dpg.get_item_pos(remote.tag("live_list"))[1]
        ) <= 1
