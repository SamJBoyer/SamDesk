"""Task Stage model: hold, release, and the armed window (no Dear PyGui).

A work order arrives on WORK_ORDER (``on_address``: the stage is an
``address_sink``, so its host subscribes ``WORK:<member_id>``). The model
joins it with the string on MODEL and passes it on to TASK with
``forward_work``, so the WORK hash keeps its ``order_id``
(``wire.work.forward_to_inputs``).

WHEN is the release. With no cable on WHEN an order is sent on arrival, the
way saved graphs already work. With a cable, the stage holds the newest unsent
order and sends it when WHEN fires (``STAMP``). A WHEN that finds nothing held
arms a window of ``ARM_SEC``; the next order inside it is released at once.
One WHEN releases one order. Cutting the WHEN cable sends what was held (the
logic tick notices). The package field ``when`` stays ``now``.

A graph runner hosts this model headless; until the cutover the canvas hosts
it too (``task_stage_app``), and that copy follows the passive-copy rule
(:class:`~samdesk_contracts.runner.canvas_copy.CanvasCopy`).
"""

from __future__ import annotations

import time
from typing import Any, Mapping, Optional

from samdesk_contracts import load_parameter_names
from samdesk_contracts.runner.canvas_copy import CanvasCopy
from samdesk_contracts.runner.model import ModelContext, NodeModel
from samdesk_contracts.wire.work import WorkUndelivered, WorkUnrouted

from task_stage_actions import ACTIONS, PINS

WHEN_NOW = "now"

# One WHEN, one TASK. A pulse that beats the order stays armed this long.
ARM_SEC = 2.0

EMPTY_NOTE = "nothing held"
PASSIVE_NOTE = "view only · runner {graph} runs this stage"


def assemble_package(
    fields: Mapping[str, Any],
    *,
    who: str,
    where: str,
    graphtype: str,
) -> dict[str, Any]:
    """The factory package: who, what, when, where, and why.

    The work order arrives on the work_order cable. The repo is the
    hash's ``what`` or ``repo_url``. ``model`` is copied from who so a
    factory launch reads the same string. An empty who does not invent a
    model.
    """
    payload = {key: value for key, value in dict(fields).items() if key != "model"}
    why = str(payload.get("why") or payload.get("instructions") or "")
    repo = str(payload.get("what") or payload.get("repo_url") or "").strip()
    place = (where or graphtype or "").strip()
    payload["who"] = str(who or "").strip()
    payload["what"] = repo
    payload["when"] = WHEN_NOW
    payload["where"] = place
    payload["why"] = why
    if repo:
        payload["repo_url"] = repo
    payload["instructions"] = why
    if payload["who"]:
        payload["model"] = payload["who"]
    if graphtype:
        payload["graphtype"] = graphtype
    return payload


def _order_name(fields: Mapping[str, Any]) -> str:
    return str(fields.get("order_id") or "") or "order"


class TaskStageModel(CanvasCopy, NodeModel):
    node_name = "TaskStage"
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS
    address_sink = True
    # Notices a WHEN cable that was cut while an order was held.
    tick_hz = 5.0
    PASSIVE_NOTE = PASSIVE_NOTE

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        # Newest unsent order while WHEN is cabled; a newer arrival replaces it.
        self.held: Optional[dict[str, Any]] = None
        # Monotonic deadline: a WHEN with nothing held releases the next order
        # that arrives before it. Not kept across a reload (another clock).
        self.armed_until = 0.0
        # Shown on the when row after a WHEN found nothing to send.
        self.note = ""
        # The last forward that failed, ``""`` after one that worked.
        self.fault = ""
        self.stamps = 0
        self.sent = 0
        self.who = ""
        # Test seam (older tests set ``_when_cabled`` on the view). ``None``
        # reads the live WHEN cable.
        self.when_cabled: Optional[bool] = None

    # --- state ------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        held = dict(self.held) if self.held is not None else None
        return {
            "held": held,
            "waiting": held is not None and self.holds_for_when(),
            "note": self.note,
            "fault": self.fault,
            "model": self.who,
            "stamps": self.stamps,
            "sent": self.sent,
            "passive": self.passive,
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        held = state.get("held")
        self.held = {str(k): v for k, v in held.items()} if isinstance(held, Mapping) else None
        self.note = str(state.get("note") or "")
        self.fault = str(state.get("fault") or "")
        self.who = str(state.get("model") or "")
        for name in ("stamps", "sent"):
            try:
                setattr(self, name, max(0, int(state.get(name) or 0)))
            except (TypeError, ValueError):
                setattr(self, name, 0)

    def start(self) -> None:
        self.who = str(self.read("model") or "").strip()

    # --- inputs -----------------------------------------------------------

    def on_value(self, pin: str, value: Any) -> None:
        if pin == "model":
            who = str(value or "").strip()
            if who != self.who:
                self.who = who
                self.changed()

    def on_when(self, pin: str) -> None:
        if pin == "when":
            self.stamp()

    def on_address(self, pin: str, fields: Mapping[str, str]) -> None:
        if self.acting_passive():
            return
        addressed = str(fields.get("input_id") or "")
        if addressed and addressed != self.ctx.member_id:
            return
        self._consider(dict(fields))

    def tick(self, dt: float) -> None:
        _ = dt
        self.release_if_open()

    # --- the hold ---------------------------------------------------------

    def _now(self) -> float:
        return time.monotonic()

    def holds_for_when(self) -> bool:
        """True while a WHEN cable is seated: orders wait for the pulse."""
        if self.when_cabled is not None:
            return bool(self.when_cabled)
        try:
            return bool(self.connected("when"))
        except Exception:  # noqa: BLE001 - a missing bus must not drop the order
            return False

    def arm_open(self) -> bool:
        return self.armed_until > self._now()

    def _clear_hold(self) -> None:
        self.held = None
        self.armed_until = 0.0
        self.note = ""

    def stamp(self) -> None:
        """STAMP. Release the held order, or arm the window and say the stage is empty."""
        self.stamps += 1
        if self.acting_passive():
            self.changed()
            return
        if self.held is not None:
            fields = self.held
            self._clear_hold()
            self._send(fields)
        else:
            self.armed_until = self._now() + ARM_SEC
            self.note = EMPTY_NOTE
        self.changed()

    def _consider(self, fields: dict[str, Any]) -> None:
        """Hold, release, or pass through. One WHEN yields at most one TASK."""
        batch: list[dict[str, Any]] = []
        if not self.holds_for_when():
            if self.held is not None:
                batch.append(self.held)
            self._clear_hold()
            batch.append(fields)
        elif self.arm_open():
            self._clear_hold()
            batch.append(fields)
        else:
            # A newer order replaces one that has not been sent.
            self.held = fields
            self.note = ""
        for item in batch:
            self._send(item)
        self.changed()

    def release_if_open(self) -> None:
        """Send a held order once WHEN is no longer cabled (nothing is left to fire it)."""
        if self.held is None or self.holds_for_when() or self.passive:
            return
        if self.acting_passive():
            return
        fields = self.held
        self._clear_hold()
        self._send(fields)
        self.changed()

    def _send(self, fields: Mapping[str, Any]) -> None:
        """Join the order with the model cabled right now and pass it on to TASK."""
        name = _order_name(fields)
        try:
            assemble = self.io_name("assemble_package")
            # ``where`` / ``graphtype`` are each factory's node name, set per
            # input when the order is passed on (``forward_payloads``).
            package = assemble(fields, who=self._who_now(), where="", graphtype="")
            if fields.get("order_id"):
                package["order_id"] = fields["order_id"]
            self.forward_work("task", package)
        except WorkUndelivered as exc:
            # A dead factory must not look like a delivery.
            self.fault = f"factory {exc}"
        except WorkUnrouted:
            # The order was consumed from the channel; say so. The hash stays.
            self.fault = f"no TASK input — order {name} not forwarded"
        except Exception as exc:  # noqa: BLE001 - one bad order must not drop the next
            self.fault = f"could not forward {name} — {exc}"
        else:
            self.fault = ""
            self.sent += 1
        self.changed()

    def _who_now(self) -> str:
        return str(self.read("model") or "").strip()
