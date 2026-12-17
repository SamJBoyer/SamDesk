"""WORK in, a cloud agent on the selected local machine, a PR out.

Same loop as CursorCloudFactory. Live hashes are REMOTERUN. An order stays queued
until the dropdown has named a machine, and until that machine has no agent
still queued or running. One machine, one agent: only the oldest waiting
order may launch. A retry keeps its place. The rest wait in arrival order
and launch when that agent finishes, errors, or is aborted. Pointing the
dropdown at a different idle machine launches the next order there. The
line is copied to ``CLOUDQUEUE:<input_id>`` so a restart does not follow
Redis SCAN order.
The line survives a restart the same way for both factories
(``CloudFactoryManager._persist_queue`` / ``_requeue_open_orders``).
The selection lives on ``CLOUDTARGET:<input_id>`` so it can change without
relaunching this process. The machine list is refreshed onto ``CLOUDMACHINES``
for the front end.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Optional

from CloudFactoryManager.manager import CloudFactoryManager
from samdesk_contracts import parameters_from_env
from samdesk_contracts.wire import remote as remote_wire

from CloudRemoteManager.machines import list_personal_machines

MACHINE_POLL_INTERVAL_SEC = 15.0


class CloudRemoteManager(CloudFactoryManager):
    """Turn orders into cloud agents on one chosen machine, one at a time."""

    def __init__(
        self,
        *,
        machines: Optional[Callable[[], list[str]]] = None,
        machine_poll_interval: float = MACHINE_POLL_INTERVAL_SEC,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("group", "CursorRemoteFactory")
        super().__init__(**kwargs)
        self.wire = remote_wire
        self._list_machines = machines or list_personal_machines
        self._machine_poll_interval = float(machine_poll_interval)
        self._next_machine_poll = 0.0
        # The machine ``_launch_ready`` just cleared. ``_order_for_launch``
        # uses it so a dropdown change during the launch cannot retarget.
        self._launch_machine = ""

    @property
    def runtime(self) -> Any:
        if self._runtime is None:
            from CloudRemoteManager.runtime import CursorRemoteFactory

            self._runtime = CursorRemoteFactory()
        return self._runtime

    def selected_machine(self) -> str:
        """The dropdown's current target, or empty when none is chosen."""
        if not self.input_id:
            return ""
        try:
            raw = self.redis.hget(remote_wire.cloudtarget_key(self.input_id), "machine")
        except Exception:  # noqa: BLE001 - a missing Redis read holds the queue
            self.log.debug("Could not read the selected machine", exc_info=True)
            return ""
        return str(raw or "").strip()

    def machine_names(self) -> list[str]:
        try:
            raw = self.redis.hget(remote_wire.CLOUDMACHINES_KEY, "names")
        except Exception:  # noqa: BLE001
            self.log.debug("Could not read the machine list", exc_info=True)
            return []
        return remote_wire.parse_machine_names(raw)

    def refresh_machines(self, *, force: bool = False) -> list[str]:
        """Publish connected personal machines for the dropdown."""
        now = time.monotonic()
        if not force and now < self._next_machine_poll:
            return self.machine_names()
        self._next_machine_poll = now + self._machine_poll_interval
        try:
            names = list(self._list_machines())
        except Exception as exc:  # noqa: BLE001 - keep the last good list
            # A timeout is a chained urllib error. exc_info writes ~40 lines
            # on every machine poll; the reason is the session line.
            self.log.warning("Could not list local machines: %s", exc)
            return self.machine_names()
        self.redis.hset(
            remote_wire.CLOUDMACHINES_KEY,
            mapping={"names": remote_wire.machine_names_json(names)},
        )
        return remote_wire.parse_machine_names(remote_wire.machine_names_json(names))

    def seed_target_from_env(self) -> None:
        """Graph parameter MACHINE, used only when the dropdown has not written yet."""
        machine = str(parameters_from_env().get("MACHINE") or "").strip()
        if not machine or not self.input_id or self.selected_machine():
            return
        self.redis.hset(
            remote_wire.cloudtarget_key(self.input_id),
            mapping={"machine": machine},
        )

    def _launch_ready(self, fields: dict[str, Any]) -> bool:
        """Start this order only when it is the oldest and its machine is free.

        A later order must not cut ahead while the oldest is waiting on a
        retry. A REMOTERUN that is still queued or running occupies the
        machine named here. A handed-off run keeps status ``running`` but
        stores ``pr_url``; ``live_runs`` leaves it out, so the next order
        may launch.
        """
        if self._pending and fields is not self._pending[0][1]:
            return False
        machine = self.selected_machine()
        if not machine or self._machine_occupied(machine):
            self._launch_machine = ""
            return False
        self._launch_machine = machine
        return True

    def _machine_occupied(self, machine: str) -> bool:
        """True while this machine has an agent that is still queued or running."""
        for _agent_id, run in self.live_runs():
            if run.get("machine") == machine:
                return True
        return False

    def _order_for_launch(self, order: dict[str, Any]) -> dict[str, Any]:
        machine = self._launch_machine or self.selected_machine()
        self._launch_machine = ""
        return {**order, "machine": machine}

    def _run_fields(self, order: dict[str, Any], handle: Any) -> dict[str, str]:
        return self.wire.cloudrun_fields(
            order_id=order["order_id"],
            repo_url=order["repo_url"],
            title=order["title"],
            status=self.wire.STATUS_RUNNING,
            run_id=handle.run_id,
            machine=str(order.get("machine") or ""),
            ref=str(order.get("ref") or ""),
            **self._ticket_wire(order),
        )

    def poll_once(self) -> int:
        self.refresh_machines()
        return super().poll_once()

    def run_forever(self) -> None:
        self.seed_target_from_env()
        super().run_forever()


def main() -> None:
    CloudRemoteManager().run_forever()


if __name__ == "__main__":
    main()
