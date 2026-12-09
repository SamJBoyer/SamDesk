"""Merge Resolver, CursorCloudFactory, and Issue Selector size their lists from MAX_DEPTH.

The canvas is a viewer: rows are seeded on the member's model inside the
in-process graph runner (``on_runner``), and the views draw the state the
runner publishes. The depth field sends ``set_max_depth`` to the runner.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

import dearpygui.dearpygui as dpg
import pytest
from samdesk_ui.layout import fitted_well_height, well_height

pytestmark = pytest.mark.canvas


def on_runner(harness, fn: Callable[[], Any]) -> Any:
    """Run ``fn`` on the runner's loop thread, where its models live, then settle the board."""
    done = threading.Event()
    out: dict[str, Any] = {}

    def run() -> None:
        try:
            out["value"] = fn()
        except BaseException as exc:  # handed back to the test thread
            out["error"] = exc
        finally:
            done.set()

    harness.runner.scheduler.call_soon(run)
    assert done.wait(10), "the runner loop did not run the call"
    if "error" in out:
        raise out["error"]
    harness.settle()
    return out.get("value")


def _set_depth(harness, gate, depth: int) -> None:
    """Type a depth into the field and let the runner answer."""
    gate.set("max_depth", depth)
    gate.fire("max_depth", depth)
    harness.settle()


def test_merge_resolver_depth_caps_the_rows_shown(harness) -> None:
    """The board reserves MAX_DEPTH rows and scrolls past that."""
    from merge_resolver_model import GateRow

    gate = harness.drop("MergeResolver")
    model = harness.live_model(gate)
    on_runner(
        harness,
        lambda: model._sync_rows(
            [GateRow(n, f"pr {n}", "", f"cursor/pr-{n}", "dev") for n in range(1, 7)]
        ),
    )
    harness.wait_for_widget(gate, "issue_btn_6")

    def height() -> int:
        return dpg.get_item_configuration(gate.require("issue_scroll"))["height"]

    assert height() == well_height(2)
    _set_depth(harness, gate, 5)
    assert height() == well_height(5)
    _set_depth(harness, gate, 9)
    assert height() == well_height(9), "the list reserves the depth, filled or not"
    on_runner(harness, lambda: model._sync_rows([]))
    harness.wait_until(lambda: not gate.exists("issue_btn_6"), message="the board to clear")
    assert height() == well_height(9), "clearing the board does not shrink it"


@pytest.fixture
def quiet_factories(monkeypatch: pytest.MonkeyPatch) -> None:
    """Factory polls land nowhere, so the rows a test seeds stay (the old ``_poll`` stub)."""
    from samdesk_contracts.runner.factory import FactoryModel

    monkeypatch.setattr(FactoryModel, "_apply_poll", lambda self, result: None)


def _seed_orders(harness, gate, rows) -> None:
    from cloud_factory_frontend.app import _LIVE

    model = harness.live_model(gate)

    def seed() -> None:
        model.orders = list(rows)
        model.changed()

    on_runner(harness, seed)
    view = _LIVE[gate.tag_prefix]
    harness.wait_until(
        lambda: len(view._orders) == len(rows), message="the queue to show the seeded orders"
    )
    harness.pump(1)


@pytest.mark.usefixtures("quiet_factories")
def test_factory_queue_grows_up_to_max_depth(harness) -> None:
    """Each well reserves MAX_DEPTH rows and scrolls past that."""
    from cloud_factory_frontend.app import OrderRow, read_parameters

    gate = harness.drop("CursorCloudFactory")
    remote = harness.drop("CursorRemoteFactory")
    assert gate.exists("max_depth")
    assert remote.exists("max_depth")

    _seed_orders(harness, gate, [OrderRow(f"ord-{n}", f"order {n}", "") for n in range(1, 7)])

    def height(suffix: str = "queue_list") -> int:
        return dpg.get_item_configuration(gate.require(suffix))["height"]

    assert height() == fitted_well_height(2, 1.0)
    assert height("live_list") == height()
    assert height("complete_list") == height()
    _set_depth(harness, gate, 5)
    assert height() == fitted_well_height(5, 1.0)
    assert height("live_list") == height()
    assert height("complete_list") == height()
    _set_depth(harness, gate, 9)
    assert height() == fitted_well_height(9, 1.0), "the wells reserve the depth"
    assert height("live_list") == height()
    assert height("complete_list") == height()
    _seed_orders(harness, gate, [])
    assert height() == fitted_well_height(9, 1.0), "an empty queue does not shrink"
    assert height("live_list") == height()
    assert height("complete_list") == height()
    assert read_parameters(gate.tag_prefix) == {"MAX_DEPTH": "9"}


@pytest.mark.usefixtures("quiet_factories")
def test_factory_depth_holds_when_a_row_appears_while_zoomed(harness) -> None:
    """A new ticket scales itself without snapping both wells back to two rows."""
    from cloud_factory_frontend.app import OrderRow
    from samdesk_canvas.board.theme import apply_theme_zoom

    gate = harness.drop("CursorCloudFactory")
    _set_depth(harness, gate, 9)
    rows = [OrderRow(f"ord-{n}", f"order {n}", "") for n in range(1, 7)]
    _seed_orders(harness, gate, rows)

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

    _seed_orders(harness, gate, [*rows, OrderRow("ord-7", "order 7", "")])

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


def test_issue_selector_below_capacity_reserves_the_depth(harness) -> None:
    """A submission under MAX_DEPTH seats every ticket and the well stays at the cap."""
    from issue_selector_app import IssueTicket, read_parameters

    gate = harness.drop("IssueSelector")
    assert gate.exists("max_depth")
    model = harness.live_model(gate)
    _set_depth(harness, gate, 5)
    on_runner(
        harness,
        lambda: model._sync_tickets([IssueTicket(n, f"ticket {n}", "", "") for n in range(1, 4)]),
    )
    harness.wait_for_widget(gate, "ticket_btn_3")
    harness.pump(1)

    def height() -> int:
        return dpg.get_item_configuration(gate.require("ticket_scroll"))["height"]

    assert height() == fitted_well_height(5, 1.0)
    for n in range(1, 4):
        assert gate.exists(f"ticket_btn_{n}")
    assert len(model._rows) == 3
    assert read_parameters(gate.tag_prefix)["MAX_DEPTH"] == "5"


def test_issue_selector_at_capacity_scrolls_like_merge_resolver(harness) -> None:
    """Past MAX_DEPTH the well stops growing and the extra tickets stay.

    Merge Resolver seats every row and scrolls. It does not drop, block, or
    reject the overflow. Issue Selector uses that same policy. Raising the
    cap reserves the new depth even when fewer tickets exist.
    """
    from issue_selector_app import IssueTicket, read_parameters

    gate = harness.drop("IssueSelector")
    model = harness.live_model(gate)
    on_runner(
        harness,
        lambda: model._sync_tickets([IssueTicket(n, f"ticket {n}", "", "") for n in range(1, 7)]),
    )
    harness.wait_for_widget(gate, "ticket_btn_6")
    harness.pump(1)

    def height() -> int:
        return dpg.get_item_configuration(gate.require("ticket_scroll"))["height"]

    assert height() == fitted_well_height(2, 1.0)
    assert len(model._rows) == 6
    _set_depth(harness, gate, 5)
    assert height() == fitted_well_height(5, 1.0)
    for n in range(1, 7):
        assert gate.exists(f"ticket_btn_{n}")
    _set_depth(harness, gate, 9)
    assert height() == fitted_well_height(9, 1.0), "the list reserves the depth"
    assert read_parameters(gate.tag_prefix) == {
        "ISSUE_LABEL": "agent-ready",
        "MAX_DEPTH": "9",
        "MUX": "work_order",
    }
