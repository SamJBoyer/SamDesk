"""Model node: search, depth queue, and click-to-broadcast."""

from __future__ import annotations

import pytest

from model_app import ModelNode, matching_models


def _bound_theme(item: str) -> str:
    import dearpygui.dearpygui as dpg

    theme = dpg.get_item_theme(item)
    if not theme:
        return ""
    return str(dpg.get_item_alias(theme) or "")


@pytest.mark.usefixtures("offline_preview")
def test_depth_keeps_the_newest_models() -> None:
    node = ModelNode({"MAX_DEPTH": "2", "SHORT_LIST": "a|b|c", "CHOSEN": "a"})
    assert node.short_list() == ["b", "c"]
    assert node._chosen == "c"


def test_popup_height_matches_the_graph_list() -> None:
    """The scroll box uses the same ImGui height the graph bar used to inline."""
    from samdesk_ui.scroll_box import popup_height

    assert popup_height(4) == 95
    assert popup_height(1) == 32
    assert popup_height(0) == 0


def test_search_matches_inside_the_model_string() -> None:
    catalog = ["grok-4.7", "composer-2.5 fast=true"]
    assert matching_models(catalog, "FAST") == ["composer-2.5 fast=true"]
    assert matching_models(catalog, "   ") == catalog
    assert matching_models(catalog, "nope") == []


@pytest.mark.usefixtures("offline_preview")
def test_use_model_picks_a_queued_row() -> None:
    node = ModelNode({"SHORT_LIST": "grok-4.7|composer-2.5", "CHOSEN": "composer-2.5"})
    assert node.use_model("grok-4.7") is True
    assert node._chosen == "grok-4.7"
    assert node.use_model("missing") is False
    assert node._chosen == "grok-4.7"


@pytest.fixture
def model_ui(offline_preview):
    import dearpygui.dearpygui as dpg

    dpg.create_context()
    node = None
    try:
        with dpg.window(tag="kit_window"):
            with dpg.node_editor(tag="kit_editor"):
                with dpg.node(tag="host", parent="kit_editor"):
                    node = ModelNode({"MAX_DEPTH": "3"})
                    node.build_ui("host", tag_prefix="host")
        node._stop.set()
        if node._thread is not None:
            node._thread.join(timeout=0.2)
        yield dpg, node
    finally:
        if node is not None:
            node.shutdown()
        if dpg.is_dearpygui_running():
            dpg.stop_dearpygui()
        dpg.destroy_context()


def test_search_filters_the_dropdown_and_a_click_selects_the_output(model_ui) -> None:
    dpg, node = model_ui
    node._catalog = [
        "grok-4.7 effort=xhigh",
        "composer-2.5 fast=true",
        "claude-opus-5-5 effort=low",
    ]
    node._on_search(None, "composer")
    assert dpg.get_item_configuration("host::catalog")["items"] == ["composer-2.5 fast=true"]

    node._on_catalog(None, "composer-2.5 fast=true")
    node._on_catalog(None, "grok-4.7 effort=xhigh")
    assert node.short_list() == ["composer-2.5 fast=true", "grok-4.7 effort=xhigh"]
    assert dpg.does_item_exist("host::queue_btn_0")
    assert not dpg.does_item_exist("host::chosen")
    assert not dpg.does_item_exist("host::short")

    assert not dpg.does_item_exist("host::queue_lamp_0")
    assert not dpg.does_item_exist("host::queue_dot_0")
    assert _bound_theme("host::queue_btn_0") == "model::queue_selected"
    assert _bound_theme("host::queue_btn_1") == "model::queue_row"

    button = "host::queue_btn_1"
    dpg.get_item_callback(button)(button, None, dpg.get_item_user_data(button))
    assert node._chosen == "grok-4.7 effort=xhigh"
    assert _bound_theme("host::queue_btn_1") == "model::queue_selected"
    assert _bound_theme("host::queue_btn_0") == "model::queue_row"


def test_the_depth_incrementor_shrinks_the_queue(model_ui) -> None:
    from samdesk_ui import layout

    dpg, node = model_ui
    for name in ("a", "b", "c"):
        assert node.select_model(name)
    node._on_depth("host::max_depth", 2)
    assert node.short_list() == ["b", "c"]
    assert dpg.get_value("host::max_depth") == 2
    assert dpg.get_item_configuration("host::queue")["height"] == layout.well_height(2)
    assert dpg.does_item_exist("host::queue_btn_1")
    assert not dpg.does_item_exist("host::queue_btn_2")
