"""RunnerTestCounter's model: counts WHEN pulses and BUMPs, publishes the count.

- ``when`` in: add ``step`` (a parameter) to the count, write ``count``, emit ``when``.
- ``level`` in (signal): remembered in state as ``level``.
- ``BUMP(by)``: public action, returns the new count.
- ``SET_LABEL(text)``: a private view input.
- 10 Hz tick: counts ticks in state (``ticks``).
"""

from __future__ import annotations

from typing import Any, Mapping

from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec
from samdesk_contracts.runner.model import NodeModel

# Edited by the reload test to prove the module is re-imported.
VERSION = 1


class CounterModel(NodeModel):
    node_name = "RunnerTestCounter"
    pins = (
        PinSpec("when", "when", "in"),
        PinSpec("level", "signal", "in"),
        PinSpec("when", "when", "out"),
        PinSpec("count", "signal", "out"),
        PinSpec("work_order", "work_order", "out"),
    )
    parameter_names = ("step",)
    actions = (
        NodeAction(
            name="BUMP",
            fn="runner_test_counter_model.bump",
            summary="Add to the count.",
            params=(ActionParam("by", "int", "How much to add."),),
            returns="the new count",
        ),
    )
    inputs = (
        NodeAction(
            name="SET_LABEL",
            fn="runner_test_counter_model.set_label",
            summary="A view input.",
            params=(ActionParam("text", "str", "Label text."),),
        ),
        NodeAction(name="FIRE", fn="runner_test_counter_model.fire", summary="Emit WHEN now."),
    )
    tick_hz = 10.0

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.count = 0
        self.label = ""
        self.level: Any = None
        self.ticks = 0
        self.started = False

    def state(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "label": self.label,
            "level": self.level,
            "ticks": self.ticks,
            "version": VERSION,
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        self.count = int(state.get("count", 0) or 0)
        self.label = str(state.get("label", "") or "")

    def start(self) -> None:
        self.started = True
        self.emit_value("count", self.count)

    def _step(self) -> int:
        try:
            return int(self.parameters().get("step") or 1)
        except ValueError:
            return 1

    def on_when(self, pin: str) -> None:
        self.count += self._step()
        self.emit_value("count", self.count)
        self.changed()
        self.emit_when("when")

    def on_value(self, pin: str, value: Any) -> None:
        if pin == "level":
            self.level = value
            self.changed()

    def tick(self, dt: float) -> None:
        self.ticks += 1
        if self.ticks % 5 == 0:
            self.changed()

    def bump(self, by: int) -> int:
        self.count += by
        self.emit_value("count", self.count)
        self.changed()
        return self.count

    def fire(self) -> None:
        self.emit_when("when")

    def set_label(self, text: str) -> None:
        self.label = text
        self.changed()
