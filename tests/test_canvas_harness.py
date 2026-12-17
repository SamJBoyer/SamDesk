"""Smoke tests for piloting the real canvas viewer.

These assert the harness itself reaches production code: the chrome the
SamDesk Engine builds, the Catalog drop path, runner-backed node views, Delete
on the selected node, and a readable screenshot. If any of these break,
canvas-level integration tests cannot be trusted.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import dearpygui.dearpygui as dpg
import pytest
from conftest import ROOT, signal_poll
from samdesk_canvas.testing import HarnessTimeout, WidgetMissing
from samdesk_engine.mcp.face import read_face

pytestmark = pytest.mark.canvas

NODES_DIR: Path = ROOT / "source" / "nodes"


def test_boot_builds_the_engine_chrome(harness) -> None:
    assert harness.model.members == {}
    from samdesk_canvas.board.display_engine import NODE_EDITOR
    from samdesk_engine.dock import ENGINE_MENU_BAR, ENGINE_WINDOW
    from samdesk_canvas.panels.catalog import CATALOG_TAG, CATALOG_TOGGLE_TAG
    from samdesk_canvas.panels.file_explorer import GRAPH_BAR_TAG, OPEN_TAG, SAVE_TAG
    from samdesk_canvas.panels.status import KEYMAP_TAG, STATUS_TAG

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
    assert dpg.does_item_exist(OPEN_TAG)
    assert dpg.does_item_exist(SAVE_TAG)
    assert not dpg.does_item_exist(f"{GRAPH_BAR_TAG}::capture")
    assert dpg.does_item_exist(STATUS_TAG)
    assert dpg.does_item_exist(KEYMAP_TAG)

    def labels(tag) -> list[str]:
        return [
            str(dpg.get_item_label(child) or "")
            for child in dpg.get_item_children(tag, slot=1) or []
        ]

    assert labels(ENGINE_MENU_BAR) == ["Graph", "View"]
    assert labels(harness.engine.menu("Graph")) == [
        "New Graph",
        "Open Graph…",
        "Graphs",
        "",
        "Save",
        "Save As…",
        "Delete Graph",
        "",
        "Clear cables",
        "",
        "Quit",
    ]
    assert labels(harness.engine.menu("View")) == ["Catalog", "Minimap"]
    save_item = next(
        child
        for child in dpg.get_item_children(harness.engine.menu("Graph"), slot=1) or []
        if dpg.get_item_label(child) == "Save"
    )
    assert dpg.get_item_configuration(save_item)["shortcut"] == "Ctrl+S"
    assert "ctrl+s save" in str(dpg.get_value(KEYMAP_TAG))
    assert not dpg.does_item_exist(f"{GRAPH_BAR_TAG}::live")


def _installed_node_names() -> set[str]:
    """Entry-point names declared by every ``source/nodes/*/pyproject.toml``."""
    names: set[str] = set()
    for manifest in sorted(NODES_DIR.glob("*/pyproject.toml")):
        data = tomllib.loads(manifest.read_text(encoding="utf-8"))
        names |= set(data["project"]["entry-points"]["SamDesk.nodes"])
    return names


def test_catalog_offers_the_installed_frontends(harness) -> None:
    from samdesk_canvas.board.samdesk_registry import all_fe_specs, palette_key
    from samdesk_canvas.panels.catalog import CATALOG_TAG

    names = {spec.name for spec in all_fe_specs()}
    installed = _installed_node_names()
    assert installed, "no node manifests found under source/nodes"
    # Equality, not a subset: a node that drops out of the catalog, or an
    # unexpected extra, fails here.
    assert names == installed, (
        f"missing from catalog: {sorted(installed - names)}; "
        f"not installed: {sorted(names - installed)}"
    )
    for name in sorted(installed):
        assert dpg.does_item_exist(f"{CATALOG_TAG}::{palette_key(name)}"), name


def test_drop_shows_the_runner_member_and_persists_the_graph(harness) -> None:
    driver = harness.drop("IssueSelector")

    assert driver.member_id in harness.model.members
    assert driver.is_hosted()
    # Tags the FE derives from the tag_prefix the host handed to FeSpec.build.
    for suffix in (
        "status_text",
        "ticket_scroll",
        "label_combo",
        "repo.in",
        "target.in",
        "when.in",
        "work_order.out",
        "command.out",
        "target.out",
        "mux",
    ):
        assert driver.exists(suffix), f"missing {suffix}: {driver.suffixes()}"
    assert not driver.exists("sequence_scroll")
    assert driver.exists("max_depth")
    assert not driver.exists("git_url")

    saved = json.loads(harness.graph_path.read_text(encoding="utf-8"))
    member = saved["members"][driver.member_id]
    assert member["type"] == "samdesk"
    assert member["node_name"] == "IssueSelector"
    assert "parameters" in member
    assert saved["connections"] == []
    assert "scale" not in member
    assert "parents" not in member
    assert "children" not in member
    assert "canvas_id" not in member


def test_widgets_are_writable_and_callbacks_are_real(harness) -> None:
    driver = harness.drop("IssueSelector")

    driver.set("label_combo", "docs")
    driver.fire("label_combo", app_data="docs")
    assert driver.get("label_combo") == "docs"
    # A label change remembers the target. It does not fetch.
    harness.pump(2)
    assert driver.get("status_text") == "WORK_ORDER mode · needs REPO"
    assert driver.shown("status_text") is False
    tip = str(dpg.get_value(f"{driver.tag_prefix}::mux::tip_text"))
    assert "WORK_ORDER mode · needs REPO" in tip
    assert "click switches" in tip
    face = read_face(driver.tag_prefix)
    assert face["status"]["text"] == "WORK_ORDER mode · needs REPO"
    assert all("needs REPO" not in item["text"] for item in face["texts"])


def test_addressing_a_missing_widget_fails_loudly(harness) -> None:
    driver = harness.drop("IssueSelector")
    with pytest.raises(WidgetMissing):
        driver.get("no_such_widget")


def test_delete_key_removes_the_member_from_the_model(harness) -> None:
    driver = harness.drop("IssueSelector")
    assert harness.model.members
    assert not dpg.does_item_exist(f"{driver.tag_prefix}::close")
    assert not dpg.does_item_exist(f"{driver.tag_prefix}::caption")

    driver.close()

    # Delete is a design command; the member leaves the board when the runner's
    # new document arrives, not when the key is pressed.
    harness.settle()
    harness.wait_until(
        lambda: driver.member_id not in harness.model.members,
        message="the runner's document without the deleted member",
    )
    assert driver.member_id not in harness.model.members
    assert not driver.is_hosted()


def test_screenshot_writes_a_real_render(harness) -> None:
    harness.drop("IssueSelector")
    path = harness.screenshot("smoke")

    assert path.is_file()
    # A minimized viewport renders nothing and yields a ~79 byte empty PNG.
    assert path.stat().st_size > 10_000, f"{path} is {path.stat().st_size} bytes"


def test_wait_until_raises_and_leaves_an_artifact(harness) -> None:
    harness.drop("IssueSelector")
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

    driver = harness.drop("IssueSelector")
    signal_poll(driver)

    # Only reachable if the FE's per-frame drain is actually running: the text
    # is written by the poll thread through _ui_queue.
    harness.wait_until(
        lambda: driver.get("status_text") == "WORK_ORDER mode · needs REPO",
        message="the first node's queue to drain through the shared frame pump",
    )


def test_two_frontends_share_one_live_pump(harness, fake_gh) -> None:
    dispatcher = harness.drop("IssueSelector")
    signal_poll(dispatcher)
    manager = harness.drop("MergeResolver")

    probe = harness.install_pump_probe()
    harness.pump(10)
    assert probe.ticks >= 8

    harness.wait_until(
        lambda: dispatcher.get("status_text") == "WORK_ORDER mode · needs REPO",
        message="Issue Selector to drain with a second FE on the board",
    )
    assert manager.exists("issue_scroll")
