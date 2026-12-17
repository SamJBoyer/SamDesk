"""Folder model: one folder grant's name on the FOLDER output, with no display.

A graph runner hosts it headless; until the canvas is a viewer the canvas
hosts the same class (``samdesk_ui.hosted_model``) and ``folder_app`` is its
view. ``source/contracts/redis/runner.md`` ("Node model") is the contract.

The pin carries the name, never the path. Each input resolves the name on the
computer it runs on. The grants are read once, when the model is built.
"""

from __future__ import annotations

from typing import Any, Mapping

from samdesk_contracts import load_parameter_names
from samdesk_contracts.folders import FolderGrant, folder_grants, is_folder_name
from samdesk_contracts.runner.model import ModelContext, NodeModel

from folder_actions import ACTIONS, PINS

PARAM_FOLDER = "FOLDER"

LAMP_GRANTED = "granted"
LAMP_MISSING = "missing"
LAMP_NONE = "none"


class FolderModel(NodeModel):
    """Broadcasts the picked grant name; LIST_FOLDERS names this computer's grants."""

    node_name = "Folder"
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self._name = str(self._parameters.get(PARAM_FOLDER, "") or "").strip()
        self._parameters[PARAM_FOLDER] = self._name
        self._grants: dict[str, FolderGrant] = folder_grants()

    # --- state ------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        return {
            "folder": self._name,
            "items": self._items(),
            "lamp": self._lamp(),
            "grants": self.list_folders(),
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        """Nothing to take back: the name is a parameter and the grants are read fresh."""

    def start(self) -> None:
        self.emit_value("folder", self._name)

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        if PARAM_FOLDER in changed:
            self.set_folder(changed[PARAM_FOLDER])

    # --- actions ----------------------------------------------------------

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
        self._parameters[PARAM_FOLDER] = text
        self.emit_value("folder", text)
        self.changed()

    # --- private ----------------------------------------------------------

    def _set_grants(self, grants: Mapping[str, FolderGrant]) -> None:
        """Replace the grants (the layout preview feeds fake ones)."""
        self._grants = dict(grants)
        self.changed()

    def _items(self) -> list[str]:
        names = sorted(self._grants)
        if self._name and self._name not in self._grants:
            names.append(self._name)
        return names

    def _lamp(self) -> str:
        if not self._name:
            return LAMP_NONE
        return LAMP_GRANTED if self._name in self._grants else LAMP_MISSING
