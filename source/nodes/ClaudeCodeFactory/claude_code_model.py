"""ClaudeCodeFactory model: the board half, with no Dear PyGui.

The back-end (``ClaudeCodeManager``) does the work: it listens on
``WORK:<member_id>``, writes one job per order into ``agent-control`` for the
``agent-host`` container (which runs the Claude Code CLI on the owner's
subscription), follows the run to a pull request on GitHub and records the
outcome. This model reads what the back-end records (``CLAUDECODERUN``,
``CLAUDECODEQUEUE``, ``CLOUDSETTLED``, ``CLOUDFINISHED``, the ``WORK`` hashes)
into the queued, running and completed lists and serves the public actions.
``samdesk_contracts.runner.factory.FactoryModel`` is the shared logic;
``source/contracts/redis/runner.md`` ("Factories") the contract.

Three things are this node's own:

- **The MODEL pin.** A MODEL cable is checked against the provider this factory
  runs. A value that is not ``anthropic:<id>`` (a Cursor id, ``cursor:<id>``) is
  refused: ``pin_fault`` says so and the node's lamp is red. A blank pin or a cut
  cable clears it. The order's model (Work Stage) is still what the back-end
  launches with.
- **Why an order failed.** The back-end writes a ``detail`` on the
  ``CLOUDSETTLED`` row of every ``error`` and ``startup_error`` (a usage limit,
  agent-host not running, a missing ``AGENT_GH_TOKEN``, a timeout, no pull
  request). The board reads it onto the failed row's tooltip and
  ``LIST_COMPLETED_ORDERS`` returns it as ``reason``.
- **The agent-host check.** The graph runner shares the ``agent-control`` volume
  (read-only use: the heartbeat file). A missing or stale heartbeat, or a runner
  that has not installed its egress filter, is ``host_fault`` and the node's
  lamp says so before an order has to fail. Without the volume (a development
  runner outside the container) nothing is asserted.

It declares the back-end, so a graph runner ``ensure``s it for the member
(``MAX_AGENTS``, ``RUN_TIMEOUT_MIN`` and ``MAX_TURNS`` are its launch
parameters). It is not an ``address_sink``: the back-end owns ``WORK:<member_id>``.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Mapping

from redis.exceptions import RedisError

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
from samdesk_contracts.wire import claude_code as claude_wire
from samdesk_contracts.wire.factory import ModelProviderError, model_for_provider

from claude_code_actions import ACTIONS, PINS

NODE_NAME = "ClaudeCodeFactory"
PROVIDER = "anthropic"
PARAM_MAX_AGENTS = "MAX_AGENTS"
PARAM_RUN_TIMEOUT_MIN = "RUN_TIMEOUT_MIN"
PARAM_MAX_TURNS = "MAX_TURNS"
# Launch parameters, with the defaults the back-end applies to an empty one.
SETTINGS = (PARAM_MAX_AGENTS, PARAM_RUN_TIMEOUT_MIN, PARAM_MAX_TURNS)
DEFAULT_MAX_AGENTS = 1
# agent-host has this many slot users (``ClaudeCodeManager.manager.MAX_SLOTS``).
MAX_AGENTS_LIMIT = 4
# A heartbeat older than this is "agent-host is not running" (agent-control.md).
HEARTBEAT_MAX_AGE_SEC = 30.0


SET_MAX_AGENTS = NodeAction(
    name="set_max_agents",
    fn="claude_code_frontend.app.set_max_agents",
    summary="How many Claude Code runs may be live at once (the agents field), 1 to 4.",
    params=(ActionParam("agents", "int", "1 to 4; out of range is clamped."),),
    returns="the number now set",
)


def clamp_agents(value: Any) -> int:
    """``value`` as a run count from 1 to the number of agent-host slots (junk is the default)."""
    try:
        number = int(float(str(value).strip()))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_MAX_AGENTS
    return max(1, min(number, MAX_AGENTS_LIMIT))


def pin_fault(value: Any) -> str:
    """Why a MODEL pin value cannot run here, or ``""`` when it can (or is blank)."""
    try:
        model_for_provider(str(value or ""), PROVIDER)
    except ModelProviderError as exc:
        return str(exc)
    return ""


def agent_control_root() -> Path:
    return Path(os.environ.get("SAMDESK_AGENT_CONTROL", "") or "/agent-control")


def host_fault(root: Path | None = None, *, now: float | None = None) -> str:
    """Why agent-host cannot take a job now, or ``""`` (it can, or this runner cannot tell).

    Reads one small file the runner rewrites every few seconds. A runner with no
    ``agent-control`` volume at all is not asserted on.
    """
    base = root or agent_control_root()
    try:
        if not base.is_dir():
            return ""
        raw = (base / "heartbeat").read_text(encoding="utf-8")
    except OSError:
        return "agent-host is not running (no heartbeat)" if base.is_dir() else ""
    try:
        beat = json.loads(raw)
        age = max(0.0, (time.time() if now is None else now) - float(beat["ts"]))
    except (ValueError, TypeError, KeyError):
        return "agent-host is not running (unreadable heartbeat)"
    if age > HEARTBEAT_MAX_AGE_SEC:
        return f"agent-host is not running (last heartbeat {age:.0f}s ago)"
    egress = str(beat.get("egress") or "")
    if egress != "filtered":
        return f"agent-host has no egress filter (egress: {egress or 'unknown'}); it takes no jobs"
    return ""


class ClaudeCodeFactoryModel(FactoryModel):
    node_name = NODE_NAME
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    backends = (NODE_NAME,)
    backend_parameter_names = SETTINGS
    actions = ACTIONS
    inputs = (depth_input("claude_code_frontend.app"), SET_MAX_AGENTS)
    wire = claude_wire

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.who = ""
        self.pin_fault_text = ""
        self.host_fault_text = ""
        self.reasons: dict[str, str] = {}

    # --- state ------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        out = super().state()
        out["model"] = self.who
        out["settings"] = {name: self._parameters.get(name, "") for name in SETTINGS}
        out["max_agents"] = clamp_agents(self._parameters.get(PARAM_MAX_AGENTS) or DEFAULT_MAX_AGENTS)
        out["pin_fault"] = self.pin_fault_text
        out["host_fault"] = self.host_fault_text
        out["reasons"] = dict(self.reasons)
        return out

    def restore(self, state: Mapping[str, Any]) -> None:
        super().restore(state)
        self.who = str(state.get("model") or "")
        self.pin_fault_text = pin_fault(self.who)
        self.host_fault_text = str(state.get("host_fault") or "")
        reasons = state.get("reasons")
        self.reasons = (
            {str(k): str(v) for k, v in reasons.items() if str(k) and str(v)}
            if isinstance(reasons, Mapping)
            else {}
        )

    def start(self) -> None:
        self._take_model(self.read("model"))
        super().start()

    def set_max_agents(self, agents: Any) -> int:
        """View input: how many runs may be live at once. Read when the back-end starts."""
        value = clamp_agents(agents)
        if str(value) != self._parameters.get(PARAM_MAX_AGENTS, ""):
            self.set_parameters({PARAM_MAX_AGENTS: str(value)})
        return value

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

    def _held_ids(self, client: Any, member_id: str) -> set[str]:
        """Order ids on this member's ``CLAUDECODEQUEUE`` line (the base reads ``CLOUDQUEUE``)."""
        if not member_id:
            return set()
        try:
            return set(
                claude_wire.parse_queue_ids(client.lrange(claude_wire.cloudqueue_key(member_id), 0, -1))
            )
        except RedisError:
            return set()

    def _fetch_more(self, client: Any, snap: Any, result: PollResult) -> None:
        """Read agent-host's heartbeat, and the failure reason of each failed completed order."""
        result.extra["host_fault"] = host_fault()
        failed = [row.order_id for row in result.completed if row.status in BAD]
        if not failed:
            result.extra["reasons"] = {}
            return
        try:
            pipe = client.pipeline()
            for order_id in failed:
                pipe.hget(claude_wire.cloudsettled_key(order_id), "detail")
            rows = list(pipe.execute())
        except RedisError:
            # A missed read keeps the reasons already known.
            return
        reasons: dict[str, str] = {}
        for order_id, raw in zip(failed, rows):
            if isinstance(raw, (bytes, bytearray)):
                raw = raw.decode("utf-8", errors="replace")
            text = " ".join(str(raw or "").split())
            if text:
                reasons[order_id] = text
        result.extra["reasons"] = reasons

    def _apply_more(self, result: PollResult, faults: list) -> None:
        reasons = result.extra.get("reasons")
        if isinstance(reasons, dict):
            self.reasons = dict(reasons)
        self.host_fault_text = str(result.extra.get("host_fault") or "")
        # The lamp and the fault line say so on every poll, not once. The fault
        # line shows the last: the cabled model, which the owner can fix at once.
        if self.host_fault_text:
            self.has_error = True
            faults.append((self.host_fault_text, None))
        if self.pin_fault_text:
            self.has_error = True
            faults.append((self.pin_fault_text, None))

    # --- actions ----------------------------------------------------------------

    def list_completed_orders(self) -> list[dict[str, str]]:  # type: ignore[override]
        return [
            {**_order_dict(row), "reason": self.reasons.get(row.order_id, "")}
            for row in self.completed
        ]
