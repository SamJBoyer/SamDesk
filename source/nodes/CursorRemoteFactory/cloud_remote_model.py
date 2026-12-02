"""CursorRemoteFactory model: the board half plus the target machine, with no Dear PyGui.

The back-end (``CloudRemoteManager``) does the work, as CursorCloudFactory's
does: it listens on ``WORK:<member_id>``, keeps the line on
``CLOUDQUEUE:<member_id>``, publishes the machine list on ``CLOUDMACHINES``,
launches onto the machine named on ``CLOUDTARGET:<member_id>``, follows each
run and records the outcome. This model reads those keys into the lists, the
queue in the back-end's order, and the machine list, and it owns the choice of
machine: ``select_available_remote`` and the dropdown (``choose_remote``, a
view input) write ``CLOUDTARGET``, and every poll re-asserts it, as the board
always did. The choice is the ``MACHINE`` parameter, so a saved graph keeps it.

A passive canvas copy (a runner hosts this member) writes no ``CLOUDTARGET``:
the runner's copy does. ``source/contracts/redis/runner.md`` ("Factories").

It declares the back-end with ``MACHINE`` as its launch parameter (the
back-end seeds ``CLOUDTARGET`` from it when nothing chose a machine yet), the
parameter the canvas's ``LAUNCHREQUEST`` sends.
"""

from __future__ import annotations

from typing import Any, Optional

from redis.exceptions import RedisError

from samdesk_contracts import load_parameter_names
from samdesk_contracts.actions import ActionParam, NodeAction
from samdesk_contracts.runner.board import depth_input
from samdesk_contracts.runner.factory import (  # noqa: F401 - names the view and tests import
    BAD,
    POLL_INTERVAL_SEC,
    FactoryModel,
    OrderRow,
    PollResult,
    PollSnapshot,
)
from samdesk_contracts.runner.model import ModelContext
from samdesk_contracts.wire import remote as remote_wire

from cloud_remote_actions import ACTIONS, PINS

NODE_NAME = "CursorRemoteFactory"
PARAM_MACHINE = "MACHINE"

CHOOSE_REMOTE = NodeAction(
    name="choose_remote",
    fn="cloud_remote_frontend.app.choose_remote",
    summary="The machine the dropdown shows (any name; select_available_remote checks the list).",
    params=(ActionParam("name", "str", "A machine name, or empty for none."),),
    returns="bool",
)


class CursorRemoteFactoryModel(FactoryModel):
    node_name = NODE_NAME
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    backends = (NODE_NAME,)
    backend_parameter_names = (PARAM_MACHINE,)
    actions = ACTIONS
    inputs = (depth_input("cloud_remote_frontend.app"), CHOOSE_REMOTE)
    wire = remote_wire

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.machine = str(self._parameters.get(PARAM_MACHINE) or "").strip()
        self.machines: list[str] = []

    def backend_parameters(self) -> dict[str, str]:
        """``MACHINE`` when the graph has one, as ``FeSpec.backend_parameters`` sends it."""
        return {key: value for key, value in super().backend_parameters().items() if value}

    # --- state ------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        out = super().state()
        out["machine"] = self.machine
        out["machines"] = list(self.machines)
        return out

    def restore(self, state: Any) -> None:
        super().restore(state)
        machines = state.get("machines")
        self.machines = (
            [str(name) for name in machines if str(name).strip()] if isinstance(machines, list) else []
        )

    def on_parameters(self, changed: Any) -> None:
        super().on_parameters(changed)
        if PARAM_MACHINE in changed:
            self.machine = str(changed[PARAM_MACHINE] or "").strip()

    def _remember_machine(self, name: str) -> None:
        self.machine = name
        if PARAM_MACHINE in self.parameter_names:
            self._parameters[PARAM_MACHINE] = name
        self.changed()

    # --- the poll ---------------------------------------------------------------

    def _target_to_assert(self) -> str:
        if not self.machine or self.acting_passive():
            return ""
        return self.machine

    def _order_queue(self, client: Any, member_id: str, rows: list[OrderRow]) -> list[OrderRow]:
        """The queue in the back-end's line (``CLOUDQUEUE``), oldest first."""
        if not member_id or not rows:
            return rows
        try:
            raw = client.lrange(remote_wire.cloudqueue_key(member_id), 0, -1)
        except RedisError:
            return rows
        order = remote_wire.parse_queue_ids(raw)
        if not order:
            return rows
        index = {order_id: pos for pos, order_id in enumerate(order)}
        return sorted(rows, key=lambda row: (index.get(row.order_id, len(index)), row.order_id))

    def _fetch_more(self, client: Any, snap: PollSnapshot, result: PollResult) -> None:
        try:
            raw = client.hget(remote_wire.CLOUDMACHINES_KEY, "names")
        except RedisError as exc:
            result.client = None
            result.extra["machine_error"] = (f"Redis read failed: {exc}", exc)
            return
        result.extra["machines"] = remote_wire.parse_machine_names(raw)
        if snap.target and snap.member_id:
            error = self._write_target(client, snap.member_id, snap.target)
            if error is not None:
                result.client = None
                result.extra["target_error"] = error

    @staticmethod
    def _write_target(
        client: Any, member_id: str, name: str
    ) -> Optional[tuple[str, BaseException]]:
        try:
            client.hset(remote_wire.cloudtarget_key(member_id), mapping={"machine": name})
        except RedisError as exc:
            return f"Redis write failed: {exc}", exc
        return None

    def _apply_more(self, result: PollResult, faults: list) -> None:
        # A Cursor Cloud Factory failure on the shared stream is not this board's.
        self.has_error = any(
            row.status in BAD for row in (*self.orders, *self.live, *self.completed)
        )
        machines = result.extra.get("machines")
        if isinstance(machines, list):
            self.machines = list(machines)
        for key in ("machine_error", "target_error"):
            failure = result.extra.get(key)
            if failure:
                self._redis = None
                self.link_down = True
                faults.append(failure)

    # --- actions ----------------------------------------------------------------

    def list_queued_orders(self) -> list[str]:  # type: ignore[override]
        return [row.order_id for row in self.orders]

    def list_running_cloud_agents(self) -> list[str]:  # type: ignore[override]
        return [row.order_id for row in self.live]

    def list_completed_orders(self) -> list[str]:  # type: ignore[override]
        return [row.order_id for row in self.completed]

    def get_completed_order_status(self, order_id: str) -> str:
        order_id = str(order_id or "").strip()
        row = next((item for item in self.completed if item.order_id == order_id), None)
        return "" if row is None else row.status

    def abort_cloud_agent(self, order_id: str) -> bool:  # type: ignore[override]
        order_id = str(order_id or "").strip()
        row = next((item for item in self.live if item.order_id == order_id), None)
        if row is None:
            return False
        return self._cancel(row.order_id, row.agent_id, remote_wire.STATUS_ERROR)

    def list_available_remote(self) -> list[str]:
        return list(self.machines)

    def select_available_remote(self, remote_id: str) -> bool:
        """Choose a machine from the list; written to ``CLOUDTARGET`` at once."""
        remote_id = str(remote_id or "").strip()
        if not remote_id or remote_id not in self.machines:
            return False
        if not self._target_now(remote_id):
            return False
        self._remember_machine(remote_id)
        return True

    def choose_remote(self, name: str) -> bool:
        """View input: the dropdown picked ``name``. Kept even when the write fails, as before."""
        name = str(name or "").strip()
        if name == self.machine:
            return True
        if self.acting_passive():
            self.changed()
            return False
        self._remember_machine(name)
        return self._target_now(name)

    def _target_now(self, name: str) -> bool:
        """Write ``CLOUDTARGET`` on the caller's thread. False (and the link reads down) on failure."""
        if self.acting_passive():
            self.changed()
            return False
        member_id = str(self.ctx.member_id or "")
        if not member_id:
            return False
        client = self._client_now()
        if client is None:
            return False
        error = self._write_target(client, member_id, name)
        if error is not None:
            self._redis = None
            self.link_down = True
            self.fault = error[0]
            self._report(*error)
            self.changed()
            return False
        return True
