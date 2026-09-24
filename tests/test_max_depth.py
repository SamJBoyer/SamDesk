"""PRManager and AutoIntegrate size their lists from MAX_DEPTH, like WorkDispatcher."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from megadesk_contracts.layout import well_height
from pr_manager_app import ROW_H as PM_ROW_H

pytestmark = pytest.mark.canvas


def test_depth_extrudes_the_list_to_fit_rows(harness) -> None:
    gate = harness.drop("pr_manager")
    start = dpg.get_item_configuration(gate.require("issue_scroll"))["height"]
    assert start == 2 * PM_ROW_H

    gate.set("max_depth", 5)
    gate.fire("max_depth", 5)

    assert dpg.get_item_configuration(gate.require("issue_scroll"))["height"] == 5 * PM_ROW_H
    content_h = dpg.get_item_configuration(f"{gate.tag_prefix}::content")["height"]
    assert content_h >= 5 * PM_ROW_H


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
