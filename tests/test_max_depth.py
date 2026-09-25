"""PRManager, AutoIntegrate, and CloudFactory size their lists from MAX_DEPTH."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from megadesk_contracts.layout import fitted_well_height, well_height

pytestmark = pytest.mark.canvas


def test_depth_extrudes_the_list_to_fit_rows(harness) -> None:
    """The board grows with the pull requests, up to MAX_DEPTH of them, then scrolls."""
    from pr_manager_app import TICKET_ROWS, _LIVE, MergeIssue

    gate = harness.drop("pr_manager")
    inst = _LIVE[gate.tag_prefix]
    inst._stop.set()
    inst._sync_rows(
        [
            MergeIssue(n, f"pr {n}", f"https://github.com/acme/widgets/pull/{n}")
            for n in range(1, 7)
        ]
    )
    harness.pump(2)

    def height() -> int:
        return dpg.get_item_configuration(gate.require("issue_scroll"))["height"]

    assert height() == well_height(2 * TICKET_ROWS)
    gate.set("max_depth", 5)
    gate.fire("max_depth", 5)
    assert height() == well_height(5 * TICKET_ROWS)
    gate.set("max_depth", 9)
    gate.fire("max_depth", 9)
    assert height() == well_height(6 * TICKET_ROWS), (
        "the list never reserves rows nothing fills"
    )


def test_auto_integrate_depth_caps_the_rows_shown(harness) -> None:
    """The board grows with the conflicts, up to MAX_DEPTH rows, then scrolls."""
    from auto_integrate_app import _LIVE, GateRow

    gate = harness.drop("auto_integrate")
    inst = _LIVE[gate.tag_prefix]
    inst._stop.set()
    inst._sync_rows(
        [GateRow(n, f"pr {n}", "", f"cursor/pr-{n}", "dev") for n in range(1, 7)]
    )
    harness.pump(2)

    def height() -> int:
        return dpg.get_item_configuration(gate.require("issue_scroll"))["height"]

    assert height() == well_height(2)
    gate.set("max_depth", 5)
    gate.fire("max_depth", 5)
    assert height() == well_height(5)
    gate.set("max_depth", 9)
    gate.fire("max_depth", 9)
    assert height() == well_height(6), "the list never reserves rows nothing fills"


def test_factory_queue_grows_up_to_max_depth(harness) -> None:
    """The queue grows with orders, up to MAX_DEPTH, then scrolls."""
    from cloud_factory_frontend.app import OrderRow, _LIVE, read_parameters

    gate = harness.drop("cloud_factory")
    remote = harness.drop("cloud_remote")
    assert gate.exists("max_depth")
    assert not remote.exists("max_depth")

    inst = _LIVE[gate.tag_prefix]
    inst._poll = lambda force=False: None
    inst._orders = [OrderRow(f"ord-{n}", f"order {n}", "") for n in range(1, 7)]
    inst._refresh_widgets()
    harness.pump(1)

    def height(suffix: str = "queue_list") -> int:
        return dpg.get_item_configuration(gate.require(suffix))["height"]

    assert height() == fitted_well_height(2, 1.0)
    assert height("live_list") == height()
    gate.set("max_depth", 5)
    gate.fire("max_depth", 5)
    assert height() == fitted_well_height(5, 1.0)
    assert height("live_list") == height()
    gate.set("max_depth", 9)
    gate.fire("max_depth", 9)
    assert height() == fitted_well_height(6, 1.0), (
        "the list never reserves rows nothing fills"
    )
    assert height("live_list") == height()
    assert read_parameters(gate.tag_prefix) == {"MAX_DEPTH": "9"}


def test_factory_depth_holds_when_a_row_appears_while_zoomed(harness) -> None:
    """A new ticket scales itself without snapping both wells back to two rows."""
    from cloud_factory_frontend.app import OrderRow, _LIVE
    from engine.theme import apply_theme_zoom

    gate = harness.drop("cloud_factory")
    inst = _LIVE[gate.tag_prefix]
    inst._poll = lambda force=False: None
    inst._max_depth = 9
    inst._orders = [OrderRow(f"ord-{n}", f"order {n}", "") for n in range(1, 7)]
    inst._refresh_widgets()

    zoom = 1.6
    harness.engine.zoom = zoom
    harness.engine.cables.zoom = zoom
    apply_theme_zoom(zoom)
    for member in harness.model.members.values():
        harness.engine.apply_member_view(member)
    harness.engine.cables.apply_zoom_hooks(zoom)
    harness.pump(1)

    def height(suffix: str = "queue_list") -> int:
        return dpg.get_item_configuration(gate.require(suffix))["height"]

    assert height() == fitted_well_height(6, zoom)
    assert height("live_list") == height()

    inst._orders.append(OrderRow("ord-7", "order 7", ""))
    inst._refresh_widgets()
    harness.pump(1)

    assert height() == fitted_well_height(7, zoom)
    assert height("live_list") == height()
    assert abs(
        dpg.get_item_pos(gate.tag("abort_btn"))[1]
        - dpg.get_item_pos(gate.tag("reject_btn"))[1]
    ) <= 1
