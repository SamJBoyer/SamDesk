"""Left panel: one catalog category. Nodes, then modules.

Drag a node icon onto the board to host that node. A module is a saved
group of notes; open it to bring those notes back.
"""

from __future__ import annotations

import dearpygui.dearpygui as dpg
from megadesk_contracts import KIND_CLOUD, KIND_MACHINE, FeSpec
from megadesk_contracts.chrome import MUTED, PAPER
from megadesk_contracts.panel import LEFT, Panel
from megadesk_contracts.pubsub import STATUS, TONE_OK, TONE_WARN

from engine.catalog_category import (
    DEFAULT_CATEGORY,
    SECTION_MODULES,
    SECTION_NODES,
    Module,
    ModuleError,
    browse_category,
    list_modules,
    load_module,
    module_stem,
    save_module,
    split_notes,
)
from engine.display_engine import PAYLOAD_TYPE
from engine.icons import ICON_PX, get_icon_texture_for_path
from engine.megadesk_registry import all_fe_specs, palette_key

CATALOG_TAG = "catalog_sidebar"
CATALOG_BODY_TAG = f"{CATALOG_TAG}::body"
CATALOG_TOGGLE_TAG = f"{CATALOG_TAG}::toggle"
CATALOG_LIST_TAG = f"{CATALOG_TAG}::list"
CATALOG_NODES_TAG = f"{CATALOG_TAG}::nodes"
CATALOG_MODULES_TAG = f"{CATALOG_TAG}::modules"
MODULE_LIST_TAG = f"{CATALOG_TAG}::module_list"
MODULE_NAME_TAG = f"{CATALOG_TAG}::module_name"
MODULE_NOTES_TAG = f"{CATALOG_TAG}::module_notes"
MODULE_SAVE_TAG = f"{CATALOG_TAG}::module_save"
MODULE_OPEN_TAG = f"{CATALOG_TAG}::module_open"
CATALOG_TITLE = "catalog"
CATALOG_WIDTH = 196
_COLUMNS = 3


def module_button_tag(name: str) -> str:
    """Tag for the control that reopens ``name``."""
    return f"{CATALOG_TAG}::module::{module_stem(name)}"


class CatalogPanel(Panel):
    panel_id = "catalog"
    slot = LEFT
    tag = CATALOG_TAG
    title = CATALOG_TITLE
    size = CATALOG_WIDTH
    collapsible = True

    def __init__(self) -> None:
        super().__init__()
        self._draft_name = ""
        self._draft_notes = ""
        self._open: Module | None = None

    def build(self, parent: str) -> None:
        """Fill ``parent`` with the category: a nodes area, then a modules area."""
        if not dpg.does_item_exist(parent):
            return
        dpg.delete_item(parent, children_only=True)
        view = browse_category(DEFAULT_CATEGORY, list(all_fe_specs()))
        with dpg.child_window(
            tag=CATALOG_LIST_TAG,
            parent=parent,
            width=-1,
            height=-1,
            border=False,
            autosize_x=False,
            autosize_y=False,
        ):
            for index, section in enumerate(view.sections):
                if index:
                    dpg.add_separator()
                if section == SECTION_NODES:
                    self._add_nodes(list(view.nodes))
                elif section == SECTION_MODULES:
                    self._add_modules(list(view.modules))

    def _add_nodes(self, specs: list[FeSpec]) -> None:
        dpg.add_text(SECTION_NODES, tag=CATALOG_NODES_TAG, color=PAPER)
        dpg.add_spacer(height=4)
        machine = [spec for spec in specs if spec.kind != KIND_CLOUD]
        cloud = [spec for spec in specs if spec.kind == KIND_CLOUD]
        self._add_kind(KIND_MACHINE, machine)
        if cloud:
            self._add_kind(KIND_CLOUD, cloud)

    def _add_modules(self, modules: list[Module]) -> None:
        dpg.add_text(SECTION_MODULES, tag=CATALOG_MODULES_TAG, color=PAPER)
        dpg.add_spacer(height=4)
        with dpg.group(tag=MODULE_LIST_TAG):
            for module in modules:
                self._add_module_row(module)
        dpg.add_input_text(
            tag=MODULE_NAME_TAG,
            width=-1,
            hint="name",
            default_value=self._draft_name,
        )
        with dpg.tooltip(MODULE_NAME_TAG):
            dpg.add_text("module name")
        dpg.add_input_text(
            tag=MODULE_NOTES_TAG,
            width=-1,
            height=64,
            multiline=True,
            hint="notes",
            default_value=self._draft_notes,
        )
        with dpg.tooltip(MODULE_NOTES_TAG):
            dpg.add_text("notes in this module")
        dpg.add_button(
            label="save",
            width=-1,
            tag=MODULE_SAVE_TAG,
            callback=self._on_save_module,
        )
        with dpg.tooltip(MODULE_SAVE_TAG):
            dpg.add_text("save this module")
        dpg.add_group(tag=MODULE_OPEN_TAG)
        self._fill_open_notes(self._open)

    def _add_module_row(self, module: Module, parent: str | None = None) -> None:
        group_kwargs: dict[str, object] = {"horizontal": True}
        if parent is not None:
            group_kwargs["parent"] = parent
        with dpg.group(**group_kwargs):
            button = dpg.add_button(
                label="open",
                width=44,
                tag=module_button_tag(module.name),
                callback=self._on_open_module,
                user_data=module.name,
            )
            with dpg.tooltip(button):
                if module.notes:
                    for note in module.notes:
                        dpg.add_text(note.text, wrap=220)
                else:
                    dpg.add_text(module.name)
            dpg.add_text(module.name, wrap=120, color=PAPER)

    def _fill_open_notes(self, module: Module | None) -> None:
        if not dpg.does_item_exist(MODULE_OPEN_TAG):
            return
        dpg.delete_item(MODULE_OPEN_TAG, children_only=True)
        if module is None:
            return
        for note in module.notes:
            dpg.add_text(note.text, parent=MODULE_OPEN_TAG, wrap=168, color=MUTED)

    def _rebuild_module_list(self) -> None:
        if not dpg.does_item_exist(MODULE_LIST_TAG):
            return
        dpg.delete_item(MODULE_LIST_TAG, children_only=True)
        for module in list_modules(DEFAULT_CATEGORY):
            self._add_module_row(module, parent=MODULE_LIST_TAG)

    def _on_open_module(self, sender=None, app_data=None, user_data=None) -> None:
        try:
            module = load_module(str(user_data or ""))
        except ModuleError as exc:
            self.publish(STATUS, {"text": str(exc), "tone": TONE_WARN})
            return
        self._remember(module)
        self._fill_open_notes(module)

    def _on_save_module(self, sender=None, app_data=None, user_data=None) -> None:
        name = str(dpg.get_value(MODULE_NAME_TAG) or "")
        raw = str(dpg.get_value(MODULE_NOTES_TAG) or "")
        try:
            saved = save_module(name, split_notes(raw), previous=self._open)
        except ModuleError as exc:
            self.publish(STATUS, {"text": str(exc), "tone": TONE_WARN})
            return
        self._remember(saved)
        self._rebuild_module_list()
        self._fill_open_notes(saved)
        self.publish(STATUS, {"text": f"saved {saved.name}", "tone": TONE_OK})

    def _remember(self, module: Module) -> None:
        self._open = module
        self._draft_name = module.name
        self._draft_notes = "\n".join(note.text for note in module.notes)
        if dpg.does_item_exist(MODULE_NAME_TAG):
            dpg.set_value(MODULE_NAME_TAG, self._draft_name)
        if dpg.does_item_exist(MODULE_NOTES_TAG):
            dpg.set_value(MODULE_NOTES_TAG, self._draft_notes)

    def _add_kind(self, kind: str, specs: list[FeSpec]) -> None:
        dpg.add_text(kind, color=MUTED)
        if not specs:
            dpg.add_spacer(height=4)
            return
        entries = [
            (palette_key(spec.name), spec.name, spec.description or "", spec.icon)
            for spec in specs
        ]
        for i in range(0, len(entries), _COLUMNS):
            with dpg.group(horizontal=True):
                for key, label, description, icon_path in entries[i : i + _COLUMNS]:
                    tex = get_icon_texture_for_path(icon_path, tag_suffix=key, name=label)
                    with dpg.group():
                        btn = dpg.add_image_button(tex, width=ICON_PX, height=ICON_PX)
                        with dpg.drag_payload(
                            parent=btn,
                            drag_data=key,
                            payload_type=PAYLOAD_TYPE,
                        ):
                            dpg.add_text(label)
                        with dpg.tooltip(btn):
                            dpg.add_text(label)
                            if description:
                                dpg.add_text(description, wrap=220, color=MUTED)
            dpg.add_spacer(height=6)
