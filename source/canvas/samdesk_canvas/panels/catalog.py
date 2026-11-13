"""Left panel: the catalog. Nodes first, then saved modules; drag either onto the board."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
from samdesk_contracts import KIND_CLOUD, KIND_MACHINE, FeSpec
from samdesk_contracts.chrome import MUTED
from samdesk_ui.panel import LEFT, Panel

from samdesk_canvas.board.display_engine import PAYLOAD_TYPE
from samdesk_canvas.board.graph_model import GraphError
from samdesk_canvas.board.icons import ICON_PX, get_icon_texture_for_path
from samdesk_canvas.board.samdesk_registry import all_fe_specs, palette_key
from samdesk_canvas.board.modules import available_modules, module_key, read_module

CATALOG_TAG = "catalog_sidebar"
CATALOG_BODY_TAG = f"{CATALOG_TAG}::body"
CATALOG_TOGGLE_TAG = f"{CATALOG_TAG}::toggle"
CATALOG_NODES_TAG = f"{CATALOG_TAG}::nodes"
CATALOG_MODULES_TAG = f"{CATALOG_TAG}::modules"
CATALOG_MAKE_MODULE_TAG = f"{CATALOG_TAG}::make_module"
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
        """Fill ``parent`` with a nodes area (machine then cloud), then a modules area."""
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
            dpg.add_text("nodes")
            with dpg.group(tag=CATALOG_NODES_TAG):
                specs = list(all_fe_specs())
                machine = [spec for spec in specs if spec.kind != KIND_CLOUD]
                cloud = [spec for spec in specs if spec.kind == KIND_CLOUD]
                self._add_kind(KIND_MACHINE, machine)
                if cloud:
                    self._add_kind(KIND_CLOUD, cloud)
            dpg.add_separator()
            dpg.add_text("modules")
            dpg.add_group(tag=CATALOG_MODULES_TAG)
            btn = dpg.add_button(
                label="make module",
                tag=CATALOG_MAKE_MODULE_TAG,
                width=-1,
                callback=self._make_module,
            )
            with dpg.tooltip(btn):
                dpg.add_text("Save the selected nodes, parameters, and cables as a module")
        self.refresh_modules()

    def refresh_modules(self) -> None:
        """Re-list saved modules under the modules header."""
        if not dpg.does_item_exist(CATALOG_MODULES_TAG):
            return
        dpg.delete_item(CATALOG_MODULES_TAG, children_only=True)
        entries = []
        for path in available_modules():
            try:
                document = read_module(path)
            except GraphError:
                continue
            names = sorted({str(r.get("node_name")) for r in document.members.values()})
            mark = path.stem.replace("module-", "m", 1)
            entries.append((module_key(path), path.stem, ", ".join(names), None, mark))
        self._add_grid(entries, parent=CATALOG_MODULES_TAG)

    def _make_module(self, sender=None, app_data=None, user_data=None) -> None:
        canvas = self.host.panel("canvas") if self.host is not None else None
        board = getattr(canvas, "board", None)
        if board is not None and board.make_module() is not None:
            self.refresh_modules()

    def _add_kind(self, kind: str, specs: list[FeSpec]) -> None:
        dpg.add_text(kind, color=MUTED)
        if not specs:
            dpg.add_spacer(height=4)
            return
        entries = [
            (palette_key(spec.name), spec.name, spec.description or "", spec.icon, spec.name)
            for spec in specs
        ]
        self._add_grid(entries)

    def _add_grid(self, entries: list, parent: int | str = 0) -> None:
        if not entries:
            return
        for i in range(0, len(entries), _COLUMNS):
            with dpg.group(horizontal=True, parent=parent):
                for key, label, description, icon_path, mark in entries[i : i + _COLUMNS]:
                    tex = get_icon_texture_for_path(icon_path, tag_suffix=key, name=mark)
                    with dpg.group():
                        btn = dpg.add_image_button(
                            tex, width=ICON_PX, height=ICON_PX, tag=f"{CATALOG_TAG}::{key}"
                        )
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
        dpg.add_spacer(height=6, parent=parent)
