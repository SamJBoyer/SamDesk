"""Folder view — the grant dropdown and its lamp. Logic lives in ``folder_model``.

The view renders the model's state (``folder``, ``items``, ``lamp``) and
forwards input: a dropdown pick sends ``SET_FOLDER``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_ui import layout
from samdesk_ui.cables import add_folder_pin
from samdesk_ui.hosted_model import ModelView
from samdesk_contracts.chrome import MUTED, STATUS_LIVE, STATUS_WARN
from samdesk_contracts.folders import FolderGrant

from folder_model import (  # noqa: F401 - re-exported for older callers
    LAMP_GRANTED,
    LAMP_MISSING,
    PARAM_FOLDER,
    FolderModel,
)

DEFAULT_WIDTH = 280
DEFAULT_HEIGHT = 72

COLOR_OK = STATUS_LIVE
COLOR_MISSING = STATUS_WARN
COLOR_DIM = MUTED

_LAMP_COLORS = {LAMP_GRANTED: COLOR_OK, LAMP_MISSING: COLOR_MISSING}

_LIVE: dict[str, "FolderNode"] = {}


class FolderNode(ModelView):
    model_class = FolderModel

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
        state = self.state()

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
                            "items": list(state["items"]),
                            "default_value": state["folder"],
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
                            "color": _LAMP_COLORS.get(state["lamp"], COLOR_DIM),
                            "tooltip": (
                                "cyan: granted here · amber: not granted on this computer "
                                "· grey: no folder"
                            ),
                        },
                    ),
                ],
            )

        add_folder_pin(tag_prefix, role="out", node="Folder")
        _LIVE[tag_prefix] = self
        dpg.set_item_user_data(parent, self.attach())

    # --- view ---------------------------------------------------------------

    def render(self, state: dict[str, Any]) -> None:
        combo = self._tag("folder")
        if dpg.does_item_exist(combo):
            dpg.configure_item(combo, items=list(state["items"]))
            dpg.set_value(combo, state["folder"])
        dot = self._tag("grant_light")
        if dpg.does_item_exist(dot):
            color = _LAMP_COLORS.get(state["lamp"], COLOR_DIM)
            dpg.configure_item(dot, fill=color, color=color)
            dpg.set_item_user_data(dot, color)

    def list_folders(self) -> list[dict[str, object]]:
        """LIST_FOLDERS. This computer's grants: name and writable, never the path."""
        return list(self.request("LIST_FOLDERS"))

    def set_folder(self, name: str) -> None:
        """SET_FOLDER. Broadcast the grant ``name``; ``""`` clears it."""
        self.request("SET_FOLDER", name=str(name or ""))

    def _on_pick(self, sender, app_data, user_data=None) -> None:
        self.set_folder(str(app_data or ""))

    def shutdown(self) -> None:
        _LIVE.pop(self._root_tag, None)
        super().shutdown()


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
    return node.hosted.parameters()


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
        fake = {name: _preview_grant(name, writable) for name, writable in grants.items()}
        node.hosted.poke(lambda model: model._set_grants(fake))

    return {"parameters": {PARAM_FOLDER: picked}, "feed": feed}
