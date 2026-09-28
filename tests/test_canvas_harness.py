"""Smoke tests for piloting the real canvas.

These assert the harness itself reaches production code: the chrome the
MegaDesk Engine builds, the Catalog drop path, tag-addressable FE widgets, Delete
on the selected node, and a readable screenshot. If any of these break, every scenario in
`test_nodeflow.py` becomes untrustworthy rather than merely failing.
"""

from __future__ import annotations

import json

import dearpygui.dearpygui as dpg
import pytest
from conftest import signal_poll
from megadesk_contracts.testing import HarnessTimeout, WidgetMissing

pytestmark = pytest.mark.canvas


def _child_text(tag: str) -> list[str]:
    found: list[str] = []
    for child in dpg.get_item_children(tag, slot=1) or []:
        try:
            found.append(str(dpg.get_value(child) or ""))
        except Exception:
            pass
        found.extend(_child_text(child))
    return found


def test_boot_builds_the_engine_chrome(harness) -> None:
    assert harness.model.members == {}
    from engine.display_engine import NODE_EDITOR
    from megadesk_engine.dock import ENGINE_MENU_BAR, ENGINE_WINDOW
    from panels.catalog import CATALOG_TAG, CATALOG_TOGGLE_TAG
    from panels.file_explorer import CAPTURE_TAG, GRAPH_BAR_TAG, SELECT_TAG
    from panels.status import KEYMAP_TAG, STATUS_TAG

    assert [p.panel_id for p in harness.engine.panels()] == [
        "files",
        "catalog",
        "canvas",
        "status",
    ]
    assert dpg.does_item_exist(ENGINE_WINDOW)
    assert dpg.does_item_exist(ENGINE_MENU_BAR)
    assert dpg.does_item_exist(CATALOG_TAG)
    assert dpg.does_item_exist(CATALOG_TOGGLE_TAG)
    assert dpg.does_item_exist(NODE_EDITOR)
    assert dpg.does_item_exist(GRAPH_BAR_TAG)
    assert dpg.does_item_exist(SELECT_TAG)
    assert dpg.does_item_exist(CAPTURE_TAG)
    assert dpg.does_item_exist(STATUS_TAG)
    assert dpg.does_item_exist(KEYMAP_TAG)

    def labels(tag) -> list[str]:
        return [
            str(dpg.get_item_label(child) or "")
            for child in dpg.get_item_children(tag, slot=1) or []
        ]

    assert labels(ENGINE_MENU_BAR) == ["Graph", "View"]
    assert labels(harness.engine.menu("Graph")) == [
        "Save",
        "Save as",
        "Capture parameters",
        "Delete graph",
        "",
        "Rewire demo patch",
        "Clear cables",
        "",
        "Quit",
    ]
    assert labels(harness.engine.menu("View")) == ["Catalog", "Minimap"]
    assert not dpg.does_item_exist(f"{GRAPH_BAR_TAG}::live")
    texts = _child_text(GRAPH_BAR_TAG)
    assert "  gate" not in texts
    assert "factory" not in texts
    assert "review" not in texts


def test_catalog_offers_the_installed_frontends(harness) -> None:
    from engine.megadesk_registry import all_fe_specs

    names = {spec.name for spec in all_fe_specs()}
    assert {"work_dispatcher", "pr_manager", "cloud_factory", "cloud_remote", "git", "pulse", "oscillator", "chroma", "stage"} <= names


def test_drop_hosts_the_fe_and_persists_the_member(harness, tmp_path) -> None:
    driver = harness.drop("work_dispatcher")

    assert driver.member_id in harness.model.members
    assert driver.is_hosted()
    # Tags the FE derives from the tag_prefix the host handed to FeSpec.build.
    for suffix in ("status_text", "ticket_scroll", "label_combo", "git.in", "poll.in", "work.out"):
        assert driver.exists(suffix), f"missing {suffix}: {driver.suffixes()}"
    assert not driver.exists("sequence_scroll")
    assert driver.exists("max_depth")
    assert not driver.exists("git_url")

    saved = json.loads((tmp_path / "graph.json").read_text(encoding="utf-8"))
    member = saved["members"][driver.member_id]
    assert member["type"] == "megadesk"
    assert member["node_name"] == "work_dispatcher"
    assert "parameters" in member
    assert saved["connections"] == []
    assert "scale" not in member
    assert "parents" not in member
    assert "children" not in member
    assert "canvas_id" not in member


def test_widgets_are_writable_and_callbacks_are_real(harness) -> None:
    driver = harness.drop("work_dispatcher")

    driver.set("label_combo", "docs")
    driver.fire("label_combo", app_data="docs")
    assert driver.get("label_combo") == "docs"
    # A label change remembers the target. It does not fetch.
    harness.pump(2)
    assert driver.get("status_text") == "Idle"


def test_addressing_a_missing_widget_fails_loudly(harness) -> None:
    driver = harness.drop("work_dispatcher")
    with pytest.raises(WidgetMissing):
        driver.get("no_such_widget")


def test_delete_key_removes_the_member_from_the_model(harness) -> None:
    driver = harness.drop("work_dispatcher")
    assert harness.model.members
    assert not dpg.does_item_exist(f"{driver.tag_prefix}::close")
    assert dpg.does_item_exist(f"{driver.tag_prefix}::caption")

    driver.close()

    assert driver.member_id not in harness.model.members
    assert not driver.is_hosted()


def test_screenshot_writes_a_real_render(harness) -> None:
    harness.drop("work_dispatcher")
    path = harness.screenshot("smoke")

    assert path.is_file()
    # A minimized viewport renders nothing and yields a ~79 byte empty PNG.
    assert path.stat().st_size > 10_000, f"{path} is {path.stat().st_size} bytes"


def test_wait_until_raises_and_leaves_an_artifact(harness) -> None:
    harness.drop("work_dispatcher")
    with pytest.raises(HarnessTimeout) as excinfo:
        harness.wait_until(lambda: False, timeout=0.2, message="the impossible")

    assert "the impossible" in str(excinfo.value)
    assert "screenshot" in str(excinfo.value)


def test_first_node_on_an_empty_board_still_updates(harness) -> None:
    """The live bug behind blocker 3.1, at canvas level.

    The committed board has three members, so the pump gets armed at frame 0
    during startup and this stays hidden. Here the board starts empty and the
    Supervisor panel is off, so the dropped node is the very first thing to
    register — after several frames have already rendered.
    """
    assert harness.model.members == {}
    assert dpg.get_frame_count() > 1

    driver = harness.drop("work_dispatcher")
    signal_poll(driver)

    # Only reachable if the FE's per-frame drain is actually running: the text
    # is written by the poll thread through _ui_queue.
    harness.wait_until(
        lambda: driver.get("status_text") == "No Git connection",
        message="the first node's queue to drain through the shared frame pump",
    )


def test_two_frontends_share_one_live_pump(harness, fake_gh) -> None:
    dispatcher = harness.drop("work_dispatcher")
    signal_poll(dispatcher)
    manager = harness.drop("pr_manager")

    probe = harness.install_pump_probe()
    harness.pump(10)
    assert probe.ticks >= 8

    harness.wait_until(
        lambda: dispatcher.get("status_text") == "No Git connection",
        message="WorkDispatcher to drain with a second FE on the board",
    )
    assert manager.exists("issue_scroll")
