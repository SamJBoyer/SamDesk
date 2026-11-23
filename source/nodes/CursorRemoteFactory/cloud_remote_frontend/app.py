"""Cursor Remote Factory: remote dropdown, queued, running, and completed orders."""

from __future__ import annotations

from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from cloud_factory_frontend.app import (
    BOARD_HEIGHT as _BOARD_HEIGHT,
    FACTORY_BOARD_W,
    MAX_DEPTH_LIMIT,
    PARAM_MAX_DEPTH,
    CursorCloudFactoryFE,
    _clamp_depth,
)
from samdesk_ui import layout
from samdesk_ui.cables import member_id_from_node
from samdesk_contracts.wire import remote as remote_wire
from samdesk_contracts.wire.factory import STATUS_ERROR, STATUS_STARTUP_ERROR
from redis.exceptions import RedisError

# Same three wells as the Cursor Cloud Factory, plus the remote row above them.
DEFAULT_WIDTH = FACTORY_BOARD_W + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = _BOARD_HEIGHT + layout.ROW_H + layout.ITEM_SPACING[1]

_LIVE: dict[str, "CursorRemoteFactoryFE"] = {}


class CursorRemoteFactoryFE(CursorCloudFactoryFE):
    """Cursor Cloud Factory board plus the remote the next launch targets."""

    def __init__(
        self,
        *,
        machine: str = "",
        parameters: Optional[Mapping[str, str]] = None,
    ) -> None:
        super().__init__({} if parameters is None else parameters)
        self.wire = remote_wire
        self._side_lamp = False
        self._machine = str(machine or "").strip()
        self._machines: list[str] = []
        self._updating_combo = False
        if not hasattr(self, "_layout"):
            self._layout = layout.LayoutScope()

    def _pin_node(self) -> str:
        return "CursorRemoteFactory"

    def _lamp_caption(self) -> str:
        return "remote"

    def _top_reserve(self) -> int:
        return layout.fitted_row_height(self._zoom) + self._px(layout.ITEM_SPACING[1])

    def _build_top(self) -> None:
        parent = self._top_parent
        if not parent or not dpg.does_item_exist(parent):
            parent = self._tag("board")
        if not dpg.does_item_exist(parent):
            parent = self._content_parent
        cells: list[tuple] = []
        if self._depth_enabled:
            cells.append(
                (
                    "int",
                    layout.W_XS,
                    self._tag("max_depth"),
                    {
                        "default_value": self._max_depth,
                        "min_value": 1,
                        "max_value": MAX_DEPTH_LIMIT,
                        "min_clamped": True,
                        "max_clamped": True,
                        "callback": self._on_depth_changed,
                        "tooltip": "rows the queue shows before it scrolls",
                    },
                )
            )
        cells.append(
            (
                "combo",
                layout.FLEX,
                self._tag("remote_combo"),
                {
                    "items": self._combo_items(),
                    "default_value": self._machine,
                    "callback": self._on_machine_changed,
                    "tooltip": "available remote",
                },
            )
        )
        cells.append(
            (
                "lamp",
                layout.LAMP,
                self._tag("error_lamp_dl"),
                {
                    "dot": self._tag("error_lamp"),
                    "tooltip": self._lamp_caption(),
                },
            )
        )
        layout.list_row(
            parent,
            self._tag("remote_row"),
            cells,
            total=FACTORY_BOARD_W,
            scope=self._layout,
        )
        dpg.bind_item_theme(self._tag("remote_row"), layout.node_body_theme())
        combo = self._tag("remote_combo")
        if dpg.does_item_exist(combo):
            dpg.configure_item(combo, height_mode=dpg.mvComboHeight_Small)
        if self._machine:
            self._write_target(self._machine)

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        super().build_ui(parent, tag_prefix=tag_prefix, width=width, height=height)
        # The parent board registers itself on the CursorCloudFactory map. This
        # node answers the same methods, but only through its own map.
        from cloud_factory_frontend.app import _LIVE as factory_live

        factory_live.pop(self._root_tag, None)
        _LIVE[self._root_tag] = self

    def shutdown(self) -> None:
        super().shutdown()
        _LIVE.pop(self._root_tag, None)

    def _queued_from_work(
        self, client, live_by_order, finished_by_order, handed_off
    ):
        rows = super()._queued_from_work(
            client, live_by_order, finished_by_order, handed_off
        )
        input_id = member_id_from_node(self._root_tag)
        if not input_id or not rows:
            return rows
        try:
            raw = client.lrange(remote_wire.cloudqueue_key(input_id), 0, -1)
        except RedisError:
            return rows
        order = remote_wire.parse_queue_ids(raw)
        if not order:
            return rows
        index = {order_id: pos for pos, order_id in enumerate(order)}
        rows.sort(key=lambda row: (index.get(row.order_id, len(index)), row.order_id))
        return rows

    def _refresh_widgets(self) -> None:
        super()._refresh_widgets()
        parent = self._tag("queue_list")
        if not dpg.does_item_exist(parent):
            return
        for row in self._orders:
            tag = self._tag(f"queue_row_{row.order_id}")
            if dpg.does_item_exist(tag):
                dpg.move_item(tag, parent=parent)

    def _poll(self, force: bool = False) -> None:
        before = self._last_poll
        super()._poll(force=force)
        if self._last_poll == before and not force:
            return
        self._limit_error_lamp()
        self._sync_machines()
        if self._machine:
            self._write_target(self._machine)
        self._paint_lamps()

    def _limit_error_lamp(self) -> None:
        """A Cursor Cloud Factory failure on the shared stream is not this board's."""
        bad = {STATUS_ERROR, STATUS_STARTUP_ERROR}
        self._has_error = any(
            row.status in bad for row in (*self._orders, *self._live, *self._completed)
        )

    def _combo_items(self) -> list[str]:
        items = list(self._machines)
        if self._machine and self._machine not in items:
            items.insert(0, self._machine)
        return items or [""]

    def _on_machine_changed(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, user_data
        if self._updating_combo:
            return
        name = str(app_data or "").strip()
        if name == self._machine:
            return
        self._machine = name
        self._write_target(name)
        if self._link_down:
            self._paint_lamps()

    def _write_target(self, name: str) -> bool:
        input_id = member_id_from_node(self._root_tag)
        if not input_id:
            return False
        if not self._connect_redis():
            self._link_down = True
            return False
        client = self._redis
        assert client is not None
        try:
            client.hset(remote_wire.cloudtarget_key(input_id), mapping={"machine": name})
        except RedisError as exc:
            self._redis = None
            self._link_down = True
            self._report_error(f"Redis write failed: {exc}", exc)
            return False
        return True

    def list_queued_orders(self) -> list[str]:
        return [row.order_id for row in self._orders]

    def list_running_cloud_agents(self) -> list[str]:
        return [row.order_id for row in self._live]

    def list_completed_orders(self) -> list[str]:
        return [row.order_id for row in self._completed]

    def get_completed_order_status(self, order_id: str) -> str:
        order_id = str(order_id or "").strip()
        row = next((item for item in self._completed if item.order_id == order_id), None)
        return "" if row is None else row.status

    def abort_cloud_agent(self, order_id: str) -> bool:
        order_id = str(order_id or "").strip()
        row = next((item for item in self._live if item.order_id == order_id), None)
        if row is None:
            return False
        return self._cancel(row.order_id, row.agent_id, self.wire.STATUS_ERROR)

    def _on_abort_live(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        order_id = next(
            (row.order_id for row in self._live if row.agent_id == self._selected_live),
            "",
        )
        self.abort_cloud_agent(order_id)

    def list_available_remote(self) -> list[str]:
        return list(self._machines)

    def select_available_remote(self, remote_id: str) -> bool:
        remote_id = str(remote_id or "").strip()
        if not remote_id or remote_id not in self._machines:
            return False
        if not self._write_target(remote_id):
            return False
        self._machine = remote_id
        tag = self._tag("remote_combo")
        if dpg.does_item_exist(tag):
            self._updating_combo = True
            try:
                dpg.configure_item(tag, items=self._combo_items())
                dpg.set_value(tag, remote_id)
            finally:
                self._updating_combo = False
        return True

    def _sync_machines(self) -> None:
        if self._redis is None:
            return
        try:
            raw = self._redis.hget(remote_wire.CLOUDMACHINES_KEY, "names")
        except RedisError as exc:
            self._redis = None
            self._link_down = True
            self._report_error(f"Redis read failed: {exc}", exc)
            return
        names = remote_wire.parse_machine_names(raw)
        if names == self._machines:
            return
        self._machines = names
        tag = self._tag("remote_combo")
        if not dpg.does_item_exist(tag):
            return
        self._updating_combo = True
        try:
            dpg.configure_item(tag, items=self._combo_items())
            dpg.set_value(tag, self._machine)
        finally:
            self._updating_combo = False


def _fe(tag_prefix: str) -> Optional[CursorRemoteFactoryFE]:
    return _LIVE.get(tag_prefix)


def list_queued_orders(tag_prefix: str) -> list[str]:
    """list_queued_orders — order ids waiting for a cloud agent."""
    fe = _fe(tag_prefix)
    return [] if fe is None else fe.list_queued_orders()


def remove_queued_order(tag_prefix: str, order_id: str) -> bool:
    """remove_queued_order — refuse an order_id from list_queued_orders."""
    fe = _fe(tag_prefix)
    return False if fe is None else fe.remove_queued_order(order_id)


def list_running_cloud_agents(tag_prefix: str) -> list[str]:
    """list_running_cloud_agents — order ids that currently have an agent."""
    fe = _fe(tag_prefix)
    return [] if fe is None else fe.list_running_cloud_agents()


def abort_cloud_agent(tag_prefix: str, order_id: str) -> bool:
    """abort_cloud_agent — file an order_id from list_running_cloud_agents as failed."""
    fe = _fe(tag_prefix)
    return False if fe is None else fe.abort_cloud_agent(order_id)


def list_completed_orders(tag_prefix: str) -> list[str]:
    """list_completed_orders — order ids that finished, failed, or were cancelled."""
    fe = _fe(tag_prefix)
    return [] if fe is None else fe.list_completed_orders()


def get_completed_order_status(tag_prefix: str, order_id: str) -> str:
    """get_completed_order_status — status of one id from list_completed_orders."""
    fe = _fe(tag_prefix)
    return "" if fe is None else fe.get_completed_order_status(order_id)


def dismiss_completed_order(tag_prefix: str, order_id: str) -> bool:
    """dismiss_completed_order — remove an order_id from list_completed_orders."""
    fe = _fe(tag_prefix)
    return False if fe is None else fe.dismiss_completed_order(order_id)


def list_available_remote(tag_prefix: str) -> list[str]:
    """list_available_remote — remote ids the dropdown can target."""
    fe = _fe(tag_prefix)
    return [] if fe is None else fe.list_available_remote()


def select_available_remote(tag_prefix: str, remote_id: str) -> bool:
    """select_available_remote — choose a remote_id from list_available_remote."""
    fe = _fe(tag_prefix)
    return False if fe is None else fe.select_available_remote(remote_id)


def read_parameters(tag_prefix: str) -> dict[str, str]:
    fe = _fe(tag_prefix)
    machine = "" if fe is None else fe._machine
    out = {"MACHINE": machine}
    depth_tag = f"{tag_prefix}::max_depth"
    if dpg.does_item_exist(depth_tag):
        out[PARAM_MAX_DEPTH] = str(_clamp_depth(dpg.get_value(depth_tag)))
    return out


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    """Module-level builder for FeSpec / SamDesk canvas hosting."""
    values = {} if parameters is None else parameters
    machine = str(values.get("MACHINE") or "")
    CursorRemoteFactoryFE(machine=machine, parameters=values).build_ui(
        parent, tag_prefix=tag_prefix, width=width, height=height
    )


def preview_fixtures(state: str):
    """Fake rows for ``scripts/node_preview.py``. ``None``: state does not apply."""
    from cloud_factory_frontend.app import LiveRow, OrderRow
    from samdesk_contracts.wire import cloud as wire

    queued = {
        "one": [OrderRow("ord-1", "Document the pump", "")],
        "many": [
            OrderRow("ord-1", "Document the pump", ""),
            OrderRow("ord-2", "Fix the intake", ""),
        ],
        "long": [
            OrderRow(
                "ord-long",
                "Rework the supervisor so every node restarts after a canvas reload",
                "",
            )
        ],
    }
    running = {
        "one": [],
        "many": [LiveRow("bc-1", "ord-9", "Stream the logs", wire.STATUS_RUNNING)],
        "long": [],
    }
    completed = {
        "one": [OrderRow("ord-done", "Ship the valve", wire.STATUS_FINISHED)],
        "many": [
            OrderRow("ord-done", "Ship the valve", wire.STATUS_FINISHED),
            OrderRow("ord-fail", "Lost the intake", STATUS_ERROR),
        ],
        "long": [
            OrderRow(
                "ord-done-long",
                "Close out the supervisor reload after the canvas comes back",
                wire.STATUS_FINISHED,
            )
        ],
    }
    if state not in queued:
        return None

    def feed(tag_prefix: str) -> None:
        node = _LIVE.get(tag_prefix)
        if node is None:
            return
        node._orders = list(queued[state])
        node._live = list(running[state])
        node._completed = list(completed[state])
        node._dismissed = set()
        node._machines = ["devbox", "laptop"]
        node._machine = "devbox"
        node._link_down = False
        node._has_error = False
        node._poll = lambda force=False: None
        node._selected_queue = node._orders[0].order_id if node._orders else ""
        node._selected_live = node._live[0].agent_id if node._live else ""
        node._selected_complete = node._completed[0].order_id if node._completed else ""
        combo = node._tag("remote_combo")
        if dpg.does_item_exist(combo):
            node._updating_combo = True
            try:
                dpg.configure_item(combo, items=node._combo_items())
                dpg.set_value(combo, node._machine)
            finally:
                node._updating_combo = False
        node._refresh_widgets()

    return {"feed": feed}


def main() -> None:
    raise SystemExit(
        "CursorRemoteFactory FE is canvas-only. Drop it from the SamDesk Catalog."
    )


if __name__ == "__main__":
    main()
