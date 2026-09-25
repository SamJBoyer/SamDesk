"""PRManager and AutoIntegrate size their lists from MAX_DEPTH, like WorkDispatcher."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from megadesk_contracts.layout import well_height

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
