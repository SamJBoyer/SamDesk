"""Catalog category: nodes first, then modules saved as grouped notes."""

from __future__ import annotations

import pytest

from engine.catalog_category import (
    SECTION_MODULES,
    SECTION_NODES,
    Module,
    ModuleError,
    Note,
    browse_category,
    compose_category,
    list_modules,
    load_module,
    module_path,
    save_module,
    split_notes,
)


def test_category_lists_nodes_above_modules() -> None:
    module = Module(name="standup", notes=(Note(id="n1", text="ship it"),))
    view = compose_category("catalog", ["git", "pulse"], [module])

    assert view.name == "catalog"
    assert view.sections == (SECTION_NODES, SECTION_MODULES)
    assert view.sections.index(SECTION_NODES) < view.sections.index(SECTION_MODULES)
    assert view.nodes == ("git", "pulse")
    assert view.modules == (module,)


def test_split_notes_keeps_one_note_per_line() -> None:
    assert split_notes(" ship it \n\n check zoom \n") == ["ship it", "check zoom"]


def test_module_saves_and_reopens_grouped_notes(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MEGADESK_MODULES_ROOT", str(tmp_path))

    saved = save_module("standup", ["ship it", "check zoom"])
    opened = load_module("standup")

    assert opened.name == "standup"
    assert [note.text for note in opened.notes] == ["ship it", "check zoom"]
    assert [note.id for note in opened.notes] == [note.id for note in saved.notes]
    assert module_path("standup").is_file()

    view = browse_category("catalog", ["git"])
    assert view.sections == (SECTION_NODES, SECTION_MODULES)
    assert view.nodes == ("git",)
    assert [module.name for module in view.modules] == ["standup"]
    assert [note.text for note in view.modules[0].notes] == ["ship it", "check zoom"]

    again = save_module("standup", ["ship it", "write the test"])
    assert again.notes[0].id == saved.notes[0].id
    assert again.notes[1].text == "write the test"
    assert again.notes[1].id != saved.notes[1].id
    assert [note.text for note in load_module("standup").notes] == [
        "ship it",
        "write the test",
    ]


def test_modules_stay_inside_their_category(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MEGADESK_MODULES_ROOT", str(tmp_path))
    save_module("zeta", ["z"])
    save_module("alpha", ["a"])
    save_module("other", ["o"], category="lab")

    assert [module.name for module in list_modules("catalog")] == ["alpha", "zeta"]
    lab = browse_category("lab", [])
    assert lab.sections[0] == SECTION_NODES
    assert lab.sections[1] == SECTION_MODULES
    assert lab.nodes == ()
    assert [module.name for module in lab.modules] == ["other"]
    assert [module.name for module in browse_category("catalog", ["git"]).modules] == [
        "alpha",
        "zeta",
    ]


def test_blank_module_name_is_rejected(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MEGADESK_MODULES_ROOT", str(tmp_path))
    with pytest.raises(ModuleError):
        save_module("   ", ["x"])
    with pytest.raises(ModuleError):
        save_module("...", ["x"])


def test_reopen_reports_a_broken_module(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MEGADESK_MODULES_ROOT", str(tmp_path))
    save_module("standup", ["ship it"])
    module_path("standup").write_text("{", encoding="utf-8")

    with pytest.raises(ModuleError):
        load_module("standup")
    assert list_modules("catalog") == []


def _preorder(tag: str | int) -> list[str]:
    import dearpygui.dearpygui as dpg

    alias = dpg.get_item_alias(tag) or ""
    found = [alias] if alias else []
    for child in dpg.get_item_children(tag, slot=1) or []:
        found.extend(_preorder(child))
    return found


@pytest.mark.canvas
def test_catalog_category_shows_modules_under_nodes(harness, tmp_path, monkeypatch) -> None:
    import dearpygui.dearpygui as dpg
    from megadesk_contracts.testing.driver import invoke_callback
    from panels.catalog import (
        CATALOG_LIST_TAG,
        CATALOG_MODULES_TAG,
        CATALOG_NODES_TAG,
        MODULE_NAME_TAG,
        MODULE_NOTES_TAG,
        MODULE_OPEN_TAG,
        MODULE_SAVE_TAG,
        module_button_tag,
    )

    monkeypatch.setenv("MEGADESK_MODULES_ROOT", str(tmp_path / "Modules"))
    panel = harness.engine.panel("catalog")
    panel.build(panel.body_tag)

    order = _preorder(CATALOG_LIST_TAG)
    assert order.index(CATALOG_NODES_TAG) < order.index(CATALOG_MODULES_TAG)

    dpg.set_value(MODULE_NAME_TAG, "standup")
    dpg.set_value(MODULE_NOTES_TAG, "ship it\ncheck zoom")
    invoke_callback(dpg.get_item_callback(MODULE_SAVE_TAG), MODULE_SAVE_TAG, None, None)

    opened = load_module("standup")
    assert [note.text for note in opened.notes] == ["ship it", "check zoom"]
    button = module_button_tag("standup")
    assert dpg.does_item_exist(button)
    order = _preorder(CATALOG_LIST_TAG)
    assert order.index(CATALOG_NODES_TAG) < order.index(CATALOG_MODULES_TAG) < order.index(button)

    dpg.set_value(MODULE_NOTES_TAG, "")
    invoke_callback(
        dpg.get_item_callback(button),
        button,
        None,
        dpg.get_item_user_data(button),
    )
    assert dpg.get_value(MODULE_NAME_TAG) == "standup"
    assert dpg.get_value(MODULE_NOTES_TAG) == "ship it\ncheck zoom"
    shown = [
        str(dpg.get_value(child) or "")
        for child in dpg.get_item_children(MODULE_OPEN_TAG, slot=1) or []
    ]
    assert shown == ["ship it", "check zoom"]
