"""Sticky Note model: the text on the square, with no display.

A graph runner hosts it headless; until the canvas is a viewer the canvas
hosts the same class (``samdesk_ui.hosted_model``) and ``sticky_note_app`` is
its view. ``NOTE`` is the graph parameter Capture writes.
"""

from __future__ import annotations

from typing import Any, Mapping

from samdesk_contracts import load_parameter_names
from samdesk_contracts.runner.model import ModelContext, NodeModel

from sticky_note_actions import ACTIONS, PINS

PARAM_NOTE = "NOTE"


class StickyNoteModel(NodeModel):
    """Keeps the note text. The view draws it and writes it back as ``NOTE``."""

    node_name = "StickyNote"
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self._text = str(self._parameters.get(PARAM_NOTE, "") or "")

    def state(self) -> dict[str, Any]:
        return {"text": self._text}

    def restore(self, state: Mapping[str, Any]) -> None:
        if "text" not in state or state["text"] is None:
            return
        self._text = str(state["text"])
        self._parameters[PARAM_NOTE] = self._text

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        if PARAM_NOTE in changed:
            self._text = str(changed[PARAM_NOTE])
