"""Merge Resolver, CursorCloudFactory, and Ticket Dispatcher size their lists from MAX_DEPTH."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from samdesk_ui.layout import fitted_well_height, well_height

pytestmark = pytest.mark.canvas


def test_merge_resolver_depth_caps_the_rows_shown(harness) -> None:
    """The board reserves MAX_DEPTH rows and scrolls past that."""
    from merge_resolver_app import _LIVE, GateRow

    gate = harness.drop("MergeResolver")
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
    assert height() == well_height(9), "the list reserves the depth, filled or not"
    inst._sync_rows([])
    harness.pump(1)
    assert height() == well_height(9), "clearing the board does not shrink it"


def test_factory_queue_grows_up_to_max_depth(harness) -> None:
    """Each well reserves MAX_DEPTH rows and scrolls past that."""
    from cloud_factory_frontend.app import OrderRow, _LIVE, read_parameters

    gate = harness.drop("CursorCloudFactory")
    remote = harness.drop("CursorRemoteFactory")
    assert gate.exists("max_depth")
    assert remote.exists("max_depth")

    inst = _LIVE[gate.tag_prefix]
    inst._poll = lambda force=False: None
    inst._orders = [OrderRow(f"ord-{n}", f"order {n}", "") for n in range(1, 7)]
    inst._refresh_widgets()
    harness.pump(1)

    def height(suffix: str = "queue_list") -> int:
        return dpg.get_item_configuration(gate.require(suffix))["height"]

    assert height() == fitted_well_height(2, 1.0)
    assert height("live_list") == height()
    assert height("complete_list") == height()
    gate.set("max_depth", 5)
    gate.fire("max_depth", 5)
    assert height() == fitted_well_height(5, 1.0)
    assert height("live_list") == height()
    assert height("complete_list") == height()
    gate.set("max_depth", 9)
    gate.fire("max_depth", 9)
    assert height() == fitted_well_height(9, 1.0), "the wells reserve the depth"
    assert height("live_list") == height()
    assert height("complete_list") == height()
    inst._orders = []
    inst._live = []
    inst._completed = []
    inst._refresh_widgets()
    harness.pump(1)
    assert height() == fitted_well_height(9, 1.0), "an empty queue does not shrink"
    assert height("live_list") == height()
    assert height("complete_list") == height()
    assert read_parameters(gate.tag_prefix) == {"MAX_DEPTH": "9"}


def test_factory_depth_holds_when_a_row_appears_while_zoomed(harness) -> None:
    """A new ticket scales itself without snapping both wells back to two rows."""
    from cloud_factory_frontend.app import OrderRow, _LIVE
    from samdesk_canvas.board.theme import apply_theme_zoom

    gate = harness.drop("CursorCloudFactory")
    inst = _LIVE[gate.tag_prefix]
    inst._poll = lambda force=False: None
    inst._max_depth = 9
    inst._orders = [OrderRow(f"ord-{n}", f"order {n}", "") for n in range(1, 7)]
    inst._refresh_widgets()

    zoom = 1.6
    harness.board.zoom = zoom
    harness.board.cables.zoom = zoom
    apply_theme_zoom(zoom)
    for member in harness.model.members.values():
        harness.board.apply_member_view(member)
    harness.board.cables.apply_zoom_hooks(zoom)
    harness.pump(1)

    def height(suffix: str = "queue_list") -> int:
        return dpg.get_item_configuration(gate.require(suffix))["height"]

    assert height() == fitted_well_height(9, zoom)
    assert height("live_list") == height()
    assert height("complete_list") == height()

    inst._orders.append(OrderRow("ord-7", "order 7", ""))
    inst._refresh_widgets()
    harness.pump(1)

    assert height() == fitted_well_height(9, zoom)
    assert height("live_list") == height()
    assert height("complete_list") == height()
    assert abs(
        dpg.get_item_pos(gate.tag("abort_btn"))[1]
        - dpg.get_item_pos(gate.tag("reject_btn"))[1]
    ) <= 1
    assert abs(
        dpg.get_item_pos(gate.tag("dismiss_btn"))[1]
        - dpg.get_item_pos(gate.tag("reject_btn"))[1]
    ) <= 1


def test_ticket_dispatcher_below_capacity_reserves_the_depth(harness) -> None:
    """A submission under MAX_DEPTH seats every ticket and the well stays at the cap."""
    from ticket_dispatcher_app import IssueTicket, _LIVE, read_parameters

    gate = harness.drop("TicketDispatcher")
    assert gate.exists("max_depth")
    inst = _LIVE[gate.tag_prefix]
    inst._stop.set()
    gate.set("max_depth", 5)
    gate.fire("max_depth", 5)
    inst._sync_tickets(
        [IssueTicket(n, f"ticket {n}", "", "") for n in range(1, 4)]
    )
    harness.pump(1)

    def height() -> int:
        return dpg.get_item_configuration(gate.require("ticket_scroll"))["height"]

    assert height() == fitted_well_height(5, 1.0)
    for n in range(1, 4):
        assert gate.exists(f"ticket_btn_{n}")
    assert len(inst._rows) == 3
    assert read_parameters(gate.tag_prefix)["MAX_DEPTH"] == "5"


def test_ticket_dispatcher_at_capacity_scrolls_like_merge_resolver(harness) -> None:
    """Past MAX_DEPTH the well stops growing and the extra tickets stay.

    Merge Resolver seats every row and scrolls. It does not drop, block, or
    reject the overflow. Ticket Dispatcher uses that same policy. Raising the
    cap reserves the new depth even when fewer tickets exist.
    """
    from ticket_dispatcher_app import IssueTicket, _LIVE, read_parameters

    gate = harness.drop("TicketDispatcher")
    inst = _LIVE[gate.tag_prefix]
    inst._stop.set()
    inst._sync_tickets(
        [IssueTicket(n, f"ticket {n}", "", "") for n in range(1, 7)]
    )
    harness.pump(1)

    def height() -> int:
        return dpg.get_item_configuration(gate.require("ticket_scroll"))["height"]

    assert height() == fitted_well_height(2, 1.0)
    assert len(inst._rows) == 6
    gate.set("max_depth", 5)
    gate.fire("max_depth", 5)
    assert height() == fitted_well_height(5, 1.0)
    for n in range(1, 7):
        assert gate.exists(f"ticket_btn_{n}")
    gate.set("max_depth", 9)
    gate.fire("max_depth", 9)
    assert height() == fitted_well_height(9, 1.0), "the list reserves the depth"
    assert read_parameters(gate.tag_prefix) == {
        "ISSUE_LABEL": "agent-ready",
        "MAX_DEPTH": "9",
        "MUX": "work_order",
    }
