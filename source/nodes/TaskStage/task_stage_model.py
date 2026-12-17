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

A graph runner is the only host of this model; ``task_stage_app`` is its view on the
canvas, which draws the published state.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Mapping, Optional

from samdesk_contracts import load_parameter_names
from samdesk_contracts.runner.io_seam import HostIo
from samdesk_contracts.runner.model import ModelContext, NodeModel
from samdesk_contracts.supervisor_client import redis_connect  # noqa: F401 - an io name
from samdesk_contracts.wire.work import HELD_BY_FIELD, WorkUndelivered, WorkUnrouted, holder_id, work_key

from task_stage_actions import ACTIONS, PINS

WHEN_NOW = "now"

# One WHEN, one TASK. A pulse that beats the order stays armed this long.
ARM_SEC = 2.0

EMPTY_NOTE = "nothing held"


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
    payload = {key: value for key, value in dict(fields).items() if key not in ("model", HELD_BY_FIELD)}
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


class TaskStageModel(HostIo, NodeModel):
    node_name = "TaskStage"
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS
    address_sink = True
    # Notices a WHEN cable that was cut while an order was held.
    tick_hz = 5.0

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
        # Redis client for the ``held_by`` mark on the WORK hash; made on first use.
        self._mark_client: Any = None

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
        if self.held is not None:
            # A restored order keeps its claim: the mark may have been lost with Redis.
            self._mark_held(self.held)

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

    def _hash_key(self, fields: Mapping[str, Any]) -> str:
        order_id = str(fields.get("order_id") or "").strip()
        return work_key(order_id) if order_id else ""

    def _mark_held(self, fields: Mapping[str, Any]) -> None:
        """Say on the order's WORK hash that this stage holds it (best effort)."""
        key = self._hash_key(fields)
        if not key:
            return
        try:
            client = self._redis_client()
            if client.exists(key):
                client.hset(key, HELD_BY_FIELD, holder_id(self.ctx.graph, self.ctx.member_id))
        except Exception:  # noqa: BLE001 - a missing mark must not lose the order
            self._mark_client = None

    def _redis_client(self) -> Any:
        if self._mark_client is None:
            self._mark_client = self.io_name("redis_connect")(self.ctx.redis_url)
        return self._mark_client

    def _unmark_held(self, fields: Optional[Mapping[str, Any]]) -> None:
        key = self._hash_key(fields) if fields else ""
        if not key:
            return
        try:
            self._redis_client().hdel(key, HELD_BY_FIELD)
        except Exception:  # noqa: BLE001
            self._mark_client = None

    def forget(self) -> None:
        """The runner calls this when the member is deleted: a deleted stage holds nothing.

        The mark is cleared on a worker thread: this runs on the runner's loop
        and a Redis that does not answer (connect 2 s, read 5 s) must not stall
        ``remove_member``. A mark that is not cleared lapses by itself once the
        member's hashes are gone (``claims.issue_claims``).
        """
        held, self.held = self.held, None
        key = self._hash_key(held) if held else ""
        if not key:
            return
        connect = self.io_name("redis_connect")
        url = self.ctx.redis_url

        def clear() -> None:
            try:
                connect(url).hdel(key, HELD_BY_FIELD)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=clear, name="task-stage-forget", daemon=True).start()

    def _clear_hold(self) -> None:
        self._unmark_held(self.held)
        self.held = None
        self.armed_until = 0.0
        self.note = ""

    def stamp(self) -> None:
        """STAMP. Release the held order, or arm the window and say the stage is empty."""
        self.stamps += 1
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
            # A newer order replaces one that has not been sent. Say so: the
            # older one is free again (its claim is released with its mark).
            old = self.held
            replaced = old is not None and not (
                old.get("order_id") and old.get("order_id") == fields.get("order_id")
            )
            if replaced:
                self._unmark_held(old)
            self.held = fields
            self._mark_held(fields)
            self.note = f"replaced held order {_order_name(old)}" if replaced else ""
        for item in batch:
            self._send(item)
        self.changed()

    def release_if_open(self) -> None:
        """Send a held order once WHEN is no longer cabled (nothing is left to fire it)."""
        if self.held is None or self.holds_for_when():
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
