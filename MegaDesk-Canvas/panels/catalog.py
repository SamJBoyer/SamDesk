"""Left panel: the node catalog. Drag an icon onto the board to host that node."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
from megadesk_contracts import KIND_CLOUD, KIND_MACHINE, FeSpec
from megadesk_contracts.chrome import MUTED
from megadesk_contracts.panel import LEFT, Panel

from engine.display_engine import PAYLOAD_TYPE
from engine.icons import ICON_PX, get_icon_texture_for_path
from engine.megadesk_registry import all_fe_specs, palette_key

CATALOG_TAG = "catalog_sidebar"
CATALOG_BODY_TAG = f"{CATALOG_TAG}::body"
CATALOG_TOGGLE_TAG = f"{CATALOG_TAG}::toggle"
CATALOG_TITLE = "catalog"
CATALOG_WIDTH = 196
_COLUMNS = 3


class CatalogPanel(Panel):
    panel_id = "catalog"
    slot = LEFT
    tag = CATALOG_TAG
    title = CATALOG_TITLE
    size = CATALOG_WIDTH
    collapsible = True

    def build(self, parent: str) -> None:
        """Fill ``parent`` with one icon per discovered FE, machine then cloud."""
        if not dpg.does_item_exist(parent):
            return
        dpg.delete_item(parent, children_only=True)
        with dpg.child_window(
            parent=parent,
            width=-1,
            height=-1,
            border=False,
            autosize_x=False,
            autosize_y=False,
        ):
            specs = list(all_fe_specs())
            machine = [spec for spec in specs if spec.kind != KIND_CLOUD]
            cloud = [spec for spec in specs if spec.kind == KIND_CLOUD]
            self._add_kind(KIND_MACHINE, machine)
            if cloud:
                self._add_kind(KIND_CLOUD, cloud)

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
