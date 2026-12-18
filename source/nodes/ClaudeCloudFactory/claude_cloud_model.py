"""ClaudeCloudFactory model: the board half, with no Dear PyGui.

The back-end (``ClaudeCloudManager``) does the work: it listens on
``WORK:<member_id>``, launches one Claude Managed Agents session per order,
follows it to a pull request and records the outcome. This model reads what the
back-end records (``CLAUDECLOUDRUN``, ``CLOUDSETTLED``, ``CLOUDFINISHED``, the
``WORK`` hashes) into the queued, running and completed lists and serves the
public actions. ``samdesk_contracts.runner.factory.FactoryModel`` is the shared
logic; ``source/contracts/redis/runner.md`` ("Factories") the contract.

Two things are this node's own:

- **The MODEL pin.** A MODEL cable is checked against the provider this factory
  runs. A value that is not ``anthropic:<id>`` (a Cursor id, ``cursor:<id>``) is
  refused: ``pin_fault`` says so and the node's lamp is red. The board keeps
  working for orders that carry their own model. A blank pin or a cut cable
  clears it. The order's model (Task Stage) is still what the back-end launches
  with.
- **Why an order failed.** A completed row that failed carries the reason the
  back-end wrote to ``CLAUDECLOUD:REASON:<order_id>`` (``budget reached`` for a
  session that hit ``BUDGET_USD``). It is shown on the row's tooltip and returned
  by ``LIST_COMPLETED_ORDERS``.

It declares the back-end, so a graph runner ``ensure``s it for the member
(``BUDGET_USD`` is its launch parameter). It is not an ``address_sink``: the
back-end owns ``WORK:<member_id>``.
"""

from __future__ import annotations

from typing import Any, Mapping

from redis.exceptions import RedisError

from decimal import Decimal, InvalidOperation

from samdesk_contracts import load_parameter_names
from samdesk_contracts.actions import ActionParam, NodeAction
from samdesk_contracts.runner.board import depth_input
from samdesk_contracts.runner.factory import (  # noqa: F401 - names the view and tests import
    BAD,
    POLL_INTERVAL_SEC,
    FactoryModel,
    LiveRow,
    OrderRow,
    PollResult,
    _order_dict,
    lamp_tip,
)
from samdesk_contracts.runner.model import ModelContext
from samdesk_contracts.wire import claude_cloud as claude_wire
from samdesk_contracts.wire.factory import ModelProviderError, model_for_provider

from claude_cloud_actions import ACTIONS, PINS

NODE_NAME = "ClaudeCloudFactory"
PROVIDER = "anthropic"
PARAM_BUDGET = "BUDGET_USD"


SET_BUDGET = NodeAction(
    name="set_budget",
    fn="claude_cloud_frontend.app.set_budget",
    summary="The hard dollar cap per session (the budget field). Empty means no cap.",
    params=(ActionParam("budget", "str", "Dollars (a positive number), or empty for no cap."),),
    returns="the budget now set",
)


def clean_budget(value: Any) -> str | None:
    """``value`` as a budget text (``""`` for none), or ``None`` when it is not a positive number."""
    text = str(value if value is not None else "").strip().lstrip("$").strip()
    if not text:
        return ""
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    return text if amount.is_finite() and amount > 0 else None


def pin_fault(value: Any) -> str:
    """Why a MODEL pin value cannot run here, or ``""`` when it can (or is blank)."""
    try:
        model_for_provider(str(value or ""), PROVIDER)
    except ModelProviderError as exc:
        return str(exc)
    return ""


class ClaudeCloudFactoryModel(FactoryModel):
    node_name = NODE_NAME
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    backends = (NODE_NAME,)
    backend_parameter_names = (PARAM_BUDGET,)
    actions = ACTIONS
    inputs = (depth_input("claude_cloud_frontend.app"), SET_BUDGET)
    wire = claude_wire

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.who = ""
        self.pin_fault_text = ""
        self.reasons: dict[str, str] = {}

    # --- state ------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        out = super().state()
        out["model"] = self.who
        out["budget"] = self._parameters.get(PARAM_BUDGET, "")
        out["pin_fault"] = self.pin_fault_text
        out["reasons"] = dict(self.reasons)
        return out

    def restore(self, state: Mapping[str, Any]) -> None:
        super().restore(state)
        self.who = str(state.get("model") or "")
        self.pin_fault_text = pin_fault(self.who)
        reasons = state.get("reasons")
        self.reasons = (
            {str(k): str(v) for k, v in reasons.items() if str(k) and str(v)}
            if isinstance(reasons, Mapping)
            else {}
        )

    def start(self) -> None:
        self._take_model(self.read("model"))
        super().start()

    def set_budget(self, budget: str) -> str:
        """View input: the cap per session. A value that is not a positive number is ignored."""
        text = clean_budget(budget)
        if text is not None and text != self._parameters.get(PARAM_BUDGET, ""):
            self.set_parameters({PARAM_BUDGET: text})
        return self._parameters.get(PARAM_BUDGET, "")

    # --- the MODEL pin ------------------------------------------------------------

    def on_value(self, pin: str, value: Any) -> None:
        if pin == "model" and self._take_model(value):
            self.changed()

    def _take_model(self, value: Any) -> bool:
        """Remember the cabled model and whether it can run here. True when something changed."""
        who = str(value or "").strip()
        fault = pin_fault(who)
        if who == self.who and fault == self.pin_fault_text:
            return False
        self.who = who
        self.pin_fault_text = fault
        if fault:
            self.has_error = True
            self._report(fault)
        return True

    # --- the poll ---------------------------------------------------------------

    def _fetch_more(self, client: Any, snap: Any, result: PollResult) -> None:
        """Read the failure reason of each failed completed order, in one round trip."""
        failed = [row.order_id for row in result.completed if row.status in BAD]
        if not failed:
            result.extra["reasons"] = {}
            return
        try:
            pipe = client.pipeline()
            for order_id in failed:
                pipe.hgetall(claude_wire.claudecloud_reason_key(order_id))
            rows = list(pipe.execute())
        except RedisError:
            # A missed read keeps the reasons already known.
            return
        reasons: dict[str, str] = {}
        for order_id, raw in zip(failed, rows):
            text = claude_wire.parse_claudecloud_reason(raw)
            if text:
                reasons[order_id] = text
        result.extra["reasons"] = reasons

    def _apply_more(self, result: PollResult, faults: list) -> None:
        reasons = result.extra.get("reasons")
        if isinstance(reasons, dict):
            self.reasons = dict(reasons)
        if self.pin_fault_text:
            # The lamp and the fault line say so on every poll, not once.
            self.has_error = True
            faults.append((self.pin_fault_text, None))

    # --- actions ----------------------------------------------------------------

    def list_completed_orders(self) -> list[dict[str, str]]:  # type: ignore[override]
        return [
            {**_order_dict(row), "reason": self.reasons.get(row.order_id, "")}
            for row in self.completed
        ]
