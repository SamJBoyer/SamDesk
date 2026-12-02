"""Pull Number model: the last pull-request number off the JSON input, with no display.

A graph runner hosts it headless; until the canvas is a viewer the canvas
hosts the same class (``samdesk_ui.hosted_model``) and ``pr_number_app`` is
its view. ``source/contracts/redis/runner.md`` ("Node model") is the contract.
"""

from __future__ import annotations

from typing import Any, Mapping

from samdesk_contracts import load_parameter_names
from samdesk_contracts.json_cable import json_at
from samdesk_contracts.runner.model import ModelContext, NodeModel

from pr_number_actions import ACTIONS, PINS


def pull_number(packet: Mapping[str, Any] | None) -> str:
    """Pull-request number on a packet, or ``""`` when that field is absent.

    ``body.number`` is the field. ``body.pull_request.number`` is the fallback.
    """
    number = json_at(packet, "body.number")
    if number is None:
        number = json_at(packet, "body.pull_request.number")
    if isinstance(number, bool) or number is None:
        return ""
    if isinstance(number, int):
        return str(number)
    if isinstance(number, float) and number.is_integer():
        return str(int(number))
    text = str(number).strip()
    return text if text.isdigit() else ""


class PRNumberModel(NodeModel):
    """Reads each ``pull_request`` packet; ``arrivals`` counts new deliveries (the view flashes)."""

    node_name = "PRNumber"
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self._number = ""
        self._delivery = ""
        self._arrivals = 0

    def state(self) -> dict[str, Any]:
        return {"number": self._number, "delivery": self._delivery, "arrivals": self._arrivals}

    def restore(self, state: Mapping[str, Any]) -> None:
        self._number = str(state.get("number") or "")
        self._delivery = str(state.get("delivery") or "")
        try:
            self._arrivals = max(0, int(state.get("arrivals", 0)))
        except (TypeError, ValueError):
            self._arrivals = 0

    def on_value(self, pin: str, value: Any) -> None:
        """A packet arrived. A cut cable (``None``) leaves the last number up."""
        if pin != "json" or not isinstance(value, Mapping):
            return
        if str(value.get("event") or "") != "pull_request":
            return
        delivery = str(value.get("delivery") or "").strip()
        if not delivery:
            return
        if delivery != self._delivery:
            self._delivery = delivery
            self._arrivals += 1
        self._number = pull_number(value)
        self.changed()
