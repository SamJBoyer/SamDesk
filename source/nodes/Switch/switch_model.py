"""Switch model: one task in, routed to the upper or the lower output (no Dear PyGui).

A task arrives on TASK (``on_address``: the switch is an ``address_sink``, so
its host subscribes ``WORK:<member_id>``). The model passes it on to the
output ``ROUTE`` names with ``forward_work``: the WORK hash keeps its
``order_id``, ``where`` and ``graphtype`` become the factory's node name, and a
cable that lands back on this switch is skipped
(``wire.work.forward_to_inputs``). ``TOGGLE`` flips ``ROUTE``; orders already
sent are not replayed. The routing arm on the face is the view's.

A graph runner hosts this model headless; until the cutover the canvas hosts
it too (``switch_app``), and that copy follows the passive-copy rule
(:class:`~samdesk_contracts.runner.canvas_copy.CanvasCopy`).
"""

from __future__ import annotations

from typing import Any, Mapping

from samdesk_contracts import load_parameter_names
from samdesk_contracts.runner.canvas_copy import CanvasCopy
from samdesk_contracts.runner.model import ModelContext, NodeModel
from samdesk_contracts.wire.work import WorkUndelivered, WorkUnrouted, forward_inputs, forward_payloads

from switch_actions import ACTIONS, PINS

PARAM_ROUTE = "ROUTE"
PIN_UPPER = "upper"
PIN_LOWER = "lower"
PIN_IN = "task"
PASSIVE_NOTE = "view only · runner {graph} runs this switch"


def normalize_route(value: object) -> str:
    """``lower`` selects the lower output. Anything else is the upper one."""
    if str(value or "").strip().lower() == PIN_LOWER:
        return PIN_LOWER
    return PIN_UPPER


def live_inputs(inputs: list[dict[str, str]], *, member_id: str) -> list[dict[str, str]]:
    """Drop a cable that lands back on this switch."""
    return forward_inputs(inputs, sender=member_id)


def payloads_for(
    fields: Mapping[str, Any], inputs: list[dict[str, str]]
) -> list[tuple[str, dict[str, Any]]]:
    """One payload per live input. The first keeps the order id.

    ``where`` becomes the destination node, which is the computer. Further
    inputs get a fresh order id when they are dispatched.
    """
    return forward_payloads(fields, inputs)


class SwitchModel(CanvasCopy, NodeModel):
    node_name = "Switch"
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS
    address_sink = True
    PASSIVE_NOTE = PASSIVE_NOTE

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self._parameters[PARAM_ROUTE] = normalize_route(self._parameters.get(PARAM_ROUTE))
        # The last forward that failed, ``""`` after one that worked.
        self.fault = ""
        self.forwarded = 0
        self.toggles = 0

    @property
    def route(self) -> str:
        return self._parameters[PARAM_ROUTE]

    # --- state ------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        return {
            "route": self.route,
            "fault": self.fault,
            "forwarded": self.forwarded,
            "toggles": self.toggles,
            "passive": self.passive,
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        self.fault = str(state.get("fault") or "")
        for name in ("forwarded", "toggles"):
            try:
                setattr(self, name, max(0, int(state.get(name) or 0)))
            except (TypeError, ValueError):
                setattr(self, name, 0)

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        if PARAM_ROUTE in changed:
            self._parameters[PARAM_ROUTE] = normalize_route(changed[PARAM_ROUTE])

    # --- actions ----------------------------------------------------------

    def toggle(self) -> None:
        """TOGGLE. Flip which output carries the next task."""
        self._parameters[PARAM_ROUTE] = PIN_LOWER if self.route == PIN_UPPER else PIN_UPPER
        self.toggles += 1
        self.changed()

    # --- the route ----------------------------------------------------------

    def on_address(self, pin: str, fields: Mapping[str, str]) -> None:
        if self.acting_passive():
            return
        addressed = str(fields.get("input_id") or "")
        if addressed and addressed != self.ctx.member_id:
            return
        route = self.route
        name = str(fields.get("order_id") or "") or "order"
        try:
            self.forward_work(route, dict(fields))
        except WorkUndelivered as exc:
            self.fault = f"input {exc}"
        except WorkUnrouted:
            # The order was consumed from the channel; say so. The hash stays.
            self.fault = f"no input on the {route} output — order {name} not forwarded"
        except Exception as exc:  # noqa: BLE001 - one bad order must not drop the next
            self.fault = f"could not forward {name} — {exc}"
        else:
            self.fault = ""
            self.forwarded += 1
        self.changed()
