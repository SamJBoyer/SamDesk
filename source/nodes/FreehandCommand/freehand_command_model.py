"""Freehand Command model: the committed prompt on the COMMAND output, with no display.

A graph runner hosts it headless; until the canvas is a viewer the canvas
hosts the same class (``samdesk_ui.hosted_model``) and
``freehand_command_app`` is its view. ``source/contracts/redis/runner.md``
("Node model") is the contract.

Only a commit reaches the model (``INSERT_PROMPT``, which Ctrl+Enter in the
view also sends). The text being typed is the view's: downstream stages react
to a COMMAND change, so a broadcast per keystroke would flood them. The
committed text is the ``PROMPT`` graph parameter.
"""

from __future__ import annotations

from typing import Any, Mapping

from samdesk_contracts import load_parameter_names
from samdesk_contracts.runner.model import ModelContext, NodeModel

from freehand_command_actions import ACTIONS, PINS

PARAM_PROMPT = "PROMPT"


class FreehandCommandModel(NodeModel):
    """Broadcasts the committed prompt; ``commits`` counts commits so a view can redraw its box."""

    node_name = "FreehandCommand"
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self._committed = str(self._parameters.get(PARAM_PROMPT, "") or "")
        self._commits = 0

    def state(self) -> dict[str, Any]:
        return {"committed": self._committed, "commits": self._commits}

    def restore(self, state: Mapping[str, Any]) -> None:
        try:
            self._commits = max(0, int(state.get("commits", 0)))
        except (TypeError, ValueError):
            self._commits = 0

    def start(self) -> None:
        self.emit_value("command", self._committed)

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        if PARAM_PROMPT in changed:
            self.insert_prompt(changed[PARAM_PROMPT])

    def insert_prompt(self, prompt: str) -> bool:
        """INSERT_PROMPT. Replace the text and broadcast it on COMMAND."""
        self._committed = "" if prompt is None else str(prompt)
        self._parameters[PARAM_PROMPT] = self._committed
        self._commits += 1
        self.emit_value("command", self._committed)
        self.changed()
        return True
