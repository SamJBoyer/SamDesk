"""Cloud Factory board scales with the graph and keeps its controls intact."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from cloud_factory_frontend.app import (
    DEFAULT_SLOTS,
    COL_W,
    _LIVE,
)
from samdesk_canvas.board.theme import apply_theme_zoom
from samdesk_contracts.wire import work as work_wire
from samdesk_ui import layout
from samdesk_ui.zoom import scaled_size

pytestmark = pytest.mark.canvas


def _set_zoom(harness, zoom: float) -> None:
    """Match ``zoom_by``: theme metrics, content box, then each board's hook."""
    harness.board.zoom = zoom
    harness.board.cables.zoom = zoom
    apply_theme_zoom(zoom)
    for member in harness.model.members.values():
        harness.board.apply_member_view(member)
    harness.board.cables.apply_zoom_hooks(zoom)
    harness.pump(1)


def _cfg(tag: str) -> dict:
    return dpg.get_item_configuration(tag)


def _box(tag: str) -> tuple[float, float, float, float]:
    state = dpg.get_item_state(tag) or {}
    rmin = state.get("rect_min")
    rsize = state.get("rect_size")
    if not rmin or not rsize:
        raise AssertionError(f"{tag} has no screen rect ({sorted(state)})")
    return (
        float(rmin[0]),
        float(rmin[1]),
        float(rmin[0]) + float(rsize[0]),
        float(rmin[1]) + float(rsize[1]),
    )


def _seed_order(redis_client) -> None:
    """One WORK hash, ``ord-1``, that both boards list as queued (no input id)."""
    redis_client.hset(
        work_wire.work_key("ord-1"),
        mapping=work_wire.stringify_work(
            {
                "order_id": "ord-1",
                "repo_url": "https://github.com/acme/widgets",
                "title": "Document the pump",
                "instructions": "Document the pump.",
            }
        ),
    )


def _wait_ticket(harness, driver) -> None:
    """The runner's model polls the order in; the view draws its row."""
    harness.wait_until(
        lambda: dpg.does_item_exist(driver.tag("queue_title_ord-1")),
        message=f"{driver.node_name} to show the queued order",
    )
    harness.pump(2)


def _assert_columns(driver, zoom: float, *, complete: bool = False) -> None:
    """Wells match, sit on the same row, scale, and stay inside the node."""
    queue = _cfg(driver.tag("queue_list"))
    live = _cfg(driver.tag("live_list"))
    abort = _cfg(driver.tag("abort_btn"))
    reject = _cfg(driver.tag("reject_btn"))
    title = _cfg(driver.tag("queue_title_ord-1"))

    assert queue["width"] == live["width"] == scaled_size(COL_W, zoom)
    assert abort["width"] == reject["width"] == scaled_size(COL_W, zoom)
    assert queue["height"] == live["height"] == layout.fitted_well_height(DEFAULT_SLOTS, zoom)
    assert abort["height"] == reject["height"] == layout.fitted_row_height(zoom)
    assert title["width"] < queue["width"]
    assert title["height"] == layout.fitted_row_height(zoom)

    assert abs(dpg.get_item_pos(driver.tag("queue_list"))[1] - dpg.get_item_pos(driver.tag("live_list"))[1]) <= 1
    assert abs(dpg.get_item_pos(driver.tag("queue_col"))[1] - dpg.get_item_pos(driver.tag("live_col"))[1]) <= 1

    suffixes = ["queue_col", "live_col", "abort_btn", "reject_btn", "queue_title_ord-1"]
    if complete:
        done = _cfg(driver.tag("complete_list"))
        dismiss = _cfg(driver.tag("dismiss_btn"))
        assert done["width"] == queue["width"]
        assert dismiss["width"] == abort["width"]
        assert done["height"] == queue["height"]
        assert dismiss["height"] == abort["height"]
        assert abs(
            dpg.get_item_pos(driver.tag("complete_list"))[1]
            - dpg.get_item_pos(driver.tag("queue_list"))[1]
        ) <= 1
        suffixes += ["complete_col", "dismiss_btn"]

    # DPG reports the node rect inside its padding. Columns and buttons stay
    # inside that box, inset by the same padding the layout check uses.
    _node_x, _node_y, node_r, node_b = _box(driver.tag_prefix)
    pad_x = layout.NODE_PADDING[0] * zoom
    pad_y = layout.NODE_PADDING[1] * zoom
    # rect_min is already inside the left padding; the right and bottom
    # edges still include it, so the drawable box stops one pad early.
    limit_r = node_r - pad_x
    limit_b = node_b - pad_y
    for suffix in suffixes:
        _x, _y, right, bottom = _box(driver.tag(suffix))
        assert right <= limit_r + 1, suffix
        assert bottom <= limit_b + 1, suffix


def test_factory_board_scales_without_collapsing(harness, redis_client) -> None:
    _seed_order(redis_client)
    factory = harness.drop("CursorCloudFactory")
    remote = harness.drop("CursorRemoteFactory")
    _wait_ticket(harness, factory)
    _wait_ticket(harness, remote)

    for zoom in (0.4, 0.5, 1.0, 1.6):
        _set_zoom(harness, zoom)
        harness.pump(2)
        assert not dpg.does_item_exist(factory.tag("error_lamp"))
        _assert_columns(factory, zoom, complete=True)
        _assert_columns(remote, zoom, complete=True)
        assert dpg.does_item_exist(remote.tag("error_lamp"))
        assert dpg.does_item_exist(remote.tag("remote_combo"))
        assert dpg.does_item_exist(remote.tag("max_depth"))

    zoom = 0.4
    harness.board.zoom = zoom
    harness.board.cables.zoom = zoom
    apply_theme_zoom(zoom)
    fresh = harness.drop("CursorCloudFactory", position=None)
    _wait_ticket(harness, fresh)
    _assert_columns(fresh, zoom, complete=True)
    assert _LIVE[fresh.tag_prefix]._zoom == zoom
