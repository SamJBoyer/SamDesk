"""Folder — a FOLDER output. Broadcasts one folder grant's name on a FOLDER out pin.

The pin carries the name, never the path. Each input resolves the name on the
computer it runs on (``samdesk_ui.cables.connected_folder``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_ui import layout
from samdesk_ui.cables import add_folder_pin, current_graph, pin_tag
from samdesk_contracts.chrome import MUTED, STATUS_LIVE, STATUS_WARN
from samdesk_contracts.folders import FolderGrant, folder_grants, is_folder_name
from samdesk_contracts.parameters import coerce_parameters

PARAM_FOLDER = "FOLDER"

DEFAULT_WIDTH = 280
DEFAULT_HEIGHT = 72

COLOR_OK = STATUS_LIVE
COLOR_MISSING = STATUS_WARN
COLOR_DIM = MUTED

_LIVE: dict[str, "FolderNode"] = {}


class FolderNode:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        values = coerce_parameters(parameters)
        self._name = values.get(PARAM_FOLDER, "").strip()
        self._grants: dict[str, FolderGrant] = folder_grants()
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        self._root_tag = tag_prefix
        _ = width, height

        with self._layout, dpg.node_attribute(
            parent=parent, attribute_type=dpg.mvNode_Attr_Static
        ) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            layout.list_row(
                body,
                self._tag("folder_row"),
                [
                    (
                        "combo",
                        layout.FLEX,
                        self._tag("folder"),
                        {
                            "items": self._items(),
                            "default_value": self._name,
                            "callback": self._on_pick,
                            "tooltip": (
                                "Folder grant broadcast on the FOLDER pin. "
                                "Grants belong to this computer: "
                                "python tools/scripts/secret_store.py grant <name> <path>"
                            ),
                        },
                    ),
                    (
                        "lamp",
                        layout.LAMP,
                        self._tag("grant_light_dl"),
                        {
                            "dot": self._tag("grant_light"),
                            "color": self._lamp_color(),
                            "tooltip": (
                                "cyan: granted here · amber: not granted on this computer "
                                "· grey: no folder"
                            ),
                        },
                    ),
                ],
            )

        add_folder_pin(tag_prefix, role="out", node="Folder")
        dpg.set_item_user_data(parent, self.attach())
        _LIVE[tag_prefix] = self

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            bus.attach(
                key,
                evaluate=self.evaluate,
                apply_zoom=self._layout.apply_zoom,
                zoomable=self.zoomable_items(),
            )

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def evaluate(self, dt: float) -> None:
        _ = dt
        bus = current_graph()
        if bus is not None:
            name = str(self._name or "").strip()
            bus.write(
                pin_tag(self._root_tag, "folder", "out"),
                {"name": name} if name else {},
            )

    def list_folders(self) -> list[dict[str, object]]:
        """LIST_FOLDERS. This computer's grants: name and writable, never the path."""
        return [
            {"name": name, "writable": grant.writable}
            for name, grant in sorted(self._grants.items())
        ]

    def set_folder(self, name: str) -> None:
        """SET_FOLDER. Broadcast the grant ``name``; ``""`` clears it."""
        text = str(name or "").strip()
        if text and not is_folder_name(text):
            raise ValueError(f"not a folder name: {text!r}")
        self._name = text
        self._refresh()

    def _items(self) -> list[str]:
        names = sorted(self._grants)
        if self._name and self._name not in self._grants:
            names.append(self._name)
        return names

    def _lamp_color(self) -> tuple[int, int, int, int]:
        if not self._name:
            return COLOR_DIM
        return COLOR_OK if self._name in self._grants else COLOR_MISSING

    def _refresh(self) -> None:
        combo = self._tag("folder")
        if dpg.does_item_exist(combo):
            dpg.configure_item(combo, items=self._items())
            dpg.set_value(combo, self._name)
        dot = self._tag("grant_light")
        if dpg.does_item_exist(dot):
            color = self._lamp_color()
            dpg.configure_item(dot, fill=color, color=color)
            dpg.set_item_user_data(dot, color)

    def _set_grants(self, grants: Mapping[str, FolderGrant]) -> None:
        self._grants = dict(grants)
        self._refresh()

    def _on_pick(self, sender, app_data, user_data=None) -> None:
        self.set_folder(str(app_data or ""))

    def shutdown(self) -> None:
        _LIVE.pop(self._root_tag, None)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    FolderNode(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def list_folders(tag_prefix: str) -> list[dict[str, object]]:
    """LIST_FOLDERS on the hosted node ``tag_prefix``; empty when it is gone."""
    node = _LIVE.get(tag_prefix)
    return node.list_folders() if node is not None else []


def set_folder(tag_prefix: str, name: str) -> None:
    """SET_FOLDER on the hosted node ``tag_prefix``."""
    node = _LIVE.get(tag_prefix)
    if node is not None:
        node.set_folder(name)


def read_parameters(tag_prefix: str) -> dict[str, str]:
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    return {PARAM_FOLDER: node._name}


def _preview_grant(name: str, writable: bool = False) -> FolderGrant:
    return FolderGrant(name=name, path=Path("/resources") / name, writable=writable)


_PREVIEW = {
    "one": ({"notes": True}, "notes"),
    "many": ({"notes": True, "inbox": False, "research-papers": False}, "inbox"),
    # 32 characters, the longest name a grant may have.
    "long": ({"notes": True}, "quarterly-reports-archive-2026q3"),
}


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply.

    ``long`` names a grant this computer lacks, so it also shows the amber lamp.
    """
    if state == "empty":
        return {}
    if state not in _PREVIEW:
        return None
    grants, picked = _PREVIEW[state]

    def feed(tag_prefix: str) -> None:
        node = _LIVE.get(tag_prefix)
        if node is None:
            return
        node._set_grants(
            {name: _preview_grant(name, writable) for name, writable in grants.items()}
        )

    return {"parameters": {PARAM_FOLDER: picked}, "feed": feed}
