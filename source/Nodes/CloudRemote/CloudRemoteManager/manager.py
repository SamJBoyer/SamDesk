"""WORK in, a cloud agent on the selected local machine, a PR out.

Same loop as CloudFactory. Live hashes are REMOTERUN. An order stays queued
until the dropdown has named a machine, and until that machine has no agent
still queued or running. One machine, one agent: only the oldest waiting
order may launch. A retry keeps its place. The rest wait in arrival order
and launch when that agent finishes, errors, or is aborted. Pointing the
dropdown at a different idle machine launches the next order there. The
line is copied to ``CLOUDQUEUE:<sink_id>`` so a restart does not follow
Redis SCAN order.
The selection lives on ``CLOUDTARGET:<sink_id>`` so it can change without
relaunching this process. The machine list is refreshed onto ``CLOUDMACHINES``
for the front end.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional

from CloudFactoryManager.manager import CloudFactoryManager
from samdesk_contracts import parameters_from_env
from samdesk_contracts.wire import remote as remote_wire
from samdesk_contracts.wire import work as work_wire

from CloudRemoteManager.machines import list_personal_machines

log = logging.getLogger("cloud_remote.manager")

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
        kwargs.setdefault("group", "cloud_remote")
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
        if not self.sink_id:
            return ""
        try:
            raw = self.redis.hget(remote_wire.cloudtarget_key(self.sink_id), "machine")
        except Exception:  # noqa: BLE001 - a missing Redis read holds the queue
            log.debug("Could not read the selected machine", exc_info=True)
            return ""
        return str(raw or "").strip()

    def machine_names(self) -> list[str]:
        try:
            raw = self.redis.hget(remote_wire.CLOUDMACHINES_KEY, "names")
        except Exception:  # noqa: BLE001
            log.debug("Could not read the machine list", exc_info=True)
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
            log.warning("Could not list local machines: %s", exc)
            return self.machine_names()
        self.redis.hset(
            remote_wire.CLOUDMACHINES_KEY,
            mapping={"names": remote_wire.machine_names_json(names)},
        )
        return remote_wire.parse_machine_names(remote_wire.machine_names_json(names))

    def seed_target_from_env(self) -> None:
        """Graph parameter MACHINE, used only when the dropdown has not written yet."""
        machine = str(parameters_from_env().get("MACHINE") or "").strip()
        if not machine or not self.sink_id or self.selected_machine():
            return
        self.redis.hset(
            remote_wire.cloudtarget_key(self.sink_id),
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

    def _queue_ids(self) -> list[str]:
        """Oldest-first order ids last written for this sink."""
        if not self.sink_id:
            return []
        try:
            raw = self.redis.lrange(remote_wire.cloudqueue_key(self.sink_id), 0, -1)
        except Exception:  # noqa: BLE001
            log.debug("Could not read the held queue", exc_info=True)
            return []
        return remote_wire.parse_queue_ids(raw)

    def _persist_queue(self) -> None:
        """Remember the in-memory line. SCAN order is not arrival order."""
        if not self.sink_id:
            return
        ids: list[str] = []
        for _key, fields in self._pending:
            order_id = str(fields.get("order_id") or "").strip()
            if order_id and order_id not in ids:
                ids.append(order_id)
        key = remote_wire.cloudqueue_key(self.sink_id)
        try:
            pipe = self.redis.pipeline()
            pipe.delete(key)
            if ids:
                pipe.rpush(key, *ids)
            pipe.execute()
        except Exception:  # noqa: BLE001
            log.debug("Could not remember the held queue", exc_info=True)

    def _requeue_open_orders(self) -> None:
        """Pick up WORK still addressed here after a restart.

        A held order lives in memory until it launches. The hash is the
        copy that survives this process, and ``CLOUDQUEUE`` is the order
        of that line. Only this sink's orders qualify — an unscoped hash
        is not a launch.
        """
        if not self.sink_id:
            return
        pending: set[str] = set()
        for _key, fields in self._pending:
            pending.add(str(fields.get("order_id") or "").strip())
        try:
            rows = work_wire.list_work(self.redis, sink_id=self.sink_id)
        except Exception:  # noqa: BLE001
            log.debug("Could not reread open WORK", exc_info=True)
            return
        saved = self._queue_ids()
        rank = {order_id: index for index, order_id in enumerate(saved)}
        eligible: list[tuple[int, int, str, dict[str, Any]]] = []
        scan_pos = 0
        for fields in rows:
            if str(fields.get("sink_id") or "").strip() != self.sink_id:
                continue
            try:
                order_id = work_wire.cloud_order_from_work(fields)["order_id"]
            except ValueError:
                continue
            if not order_id or order_id in pending:
                continue
            if self.run_for_order(order_id) is not None:
                continue
            if self.settled_order(order_id) is not None:
                continue
            position = rank.get(order_id, len(saved) + scan_pos)
            eligible.append((position, scan_pos, order_id, dict(fields)))
            scan_pos += 1
        eligible.sort(key=lambda item: (item[0], item[1]))
        for _position, _scan, order_id, fields in eligible:
            self._pending.append((work_wire.work_key(order_id), fields))
            pending.add(order_id)

    def poll_orders(self) -> int:
        self._finished_cache = None
        self._ingest()
        self._requeue_open_orders()
        launched = super().poll_orders()
        self._persist_queue()
        return launched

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
