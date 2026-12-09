"""Pulse model: the timer and the tap, with no display.

A graph runner hosts it headless; until the canvas is a viewer the canvas
hosts the same class (``samdesk_ui.hosted_model``) and ``pulse_app`` is its
view. ``source/contracts/redis/runner.md`` ("Node model") is the contract.

The timer is a scheduler timer (``ctx.port.call_later``), re-armed after each
pulse. ``TIMER_ON`` and ``TIMER_SEC`` are graph parameters; the view's
checkbox and seconds field change them through the ``set_timer`` input.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from samdesk_contracts import load_parameter_names
from samdesk_contracts.actions import ActionParam, NodeAction
from samdesk_contracts.runner.model import Cancel, ModelContext, NodeModel

from pulse_actions import ACTIONS, PINS

PARAM_TIMER_SEC = "TIMER_SEC"
PARAM_TIMER_ON = "TIMER_ON"

MIN_INTERVAL = 0.05
MAX_INTERVAL = 3600.0
DEFAULT_INTERVAL = 1.0


def truthy(value: object) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def clamp_interval(value: object) -> float:
    try:
        seconds = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        seconds = DEFAULT_INTERVAL
    if seconds != seconds:  # NaN
        seconds = DEFAULT_INTERVAL
    return min(MAX_INTERVAL, max(MIN_INTERVAL, seconds))


INPUTS: tuple[NodeAction, ...] = (
    NodeAction(
        name="set_timer",
        fn="pulse_model.set_timer",
        summary="Arm or disarm the timer and set its interval (the checkbox and the seconds field).",
        params=(
            ActionParam("on", "bool", "Whether the timer is armed."),
            ActionParam("seconds", "float", "Seconds between pulses, clamped to 0.05..3600."),
        ),
        returns="nothing",
    ),
)


class PulseModel(NodeModel):
    """Fires WHEN by hand (PULSE, an incoming WHEN) or on its timer."""

    node_name = "Pulse"
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS
    inputs = INPUTS

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self._on = False
        self._seconds = DEFAULT_INTERVAL
        self._pulses = 0
        self._started = False
        self._busy = False
        self._timer: Optional[Cancel] = None
        self._read_parameters()

    # --- state ------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        return {"timer_on": self._on, "seconds": self._seconds, "pulses": self._pulses}

    def restore(self, state: Mapping[str, Any]) -> None:
        try:
            self._pulses = max(0, int(state.get("pulses", 0)))
        except (TypeError, ValueError):
            self._pulses = 0

    # --- lifecycle --------------------------------------------------------

    def start(self) -> None:
        self._started = True
        self._arm()

    def stop(self) -> None:
        self._started = False
        self._disarm()

    def on_when(self, pin: str) -> None:
        self.pulse()

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        self._read_parameters()
        self._arm()

    # --- actions and inputs -----------------------------------------------

    def pulse(self) -> None:
        """PULSE. Emit on the WHEN output; every cabled input runs its bound action."""
        if self._busy:
            return
        self._busy = True
        try:
            self._pulses += 1
            self.changed()
            self.emit_when("when")
        finally:
            self._busy = False

    def set_timer(self, on: bool, seconds: float) -> None:
        """View input: the checkbox and the seconds field."""
        self.set_parameters(
            {
                PARAM_TIMER_ON: "1" if on else "0",
                PARAM_TIMER_SEC: str(clamp_interval(seconds)),
            }
        )
        # Always republish, so a clamped value snaps the field back.
        self.changed()

    # --- private ----------------------------------------------------------

    def _read_parameters(self) -> None:
        values = self._parameters
        self._on = truthy(values.get(PARAM_TIMER_ON, "0"))
        raw = values.get(PARAM_TIMER_SEC, "")
        self._seconds = clamp_interval(raw if str(raw).strip() else DEFAULT_INTERVAL)
        self._parameters[PARAM_TIMER_ON] = "1" if self._on else "0"
        self._parameters[PARAM_TIMER_SEC] = str(self._seconds)

    def _disarm(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _arm(self) -> None:
        self._disarm()
        if self._started and self._on:
            self._timer = self.ctx.port.call_later(self._seconds, self._fire)

    def _fire(self) -> None:
        self._timer = None
        self._arm()
        self.pulse()
