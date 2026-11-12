"""CloudRemote board: machine dropdown, queued orders, running agents, abort."""

from __future__ import annotations

from typing import Optional

import dearpygui.dearpygui as dpg
from cloud_factory_frontend.app import (
    BOARD_HEIGHT as _BOARD_HEIGHT,
    BOARD_W,
    CloudFactoryFE,
)
from samdesk_contracts import layout
from samdesk_contracts.cables import member_id_from_node
from samdesk_contracts.wire import remote as remote_wire
from samdesk_contracts.wire.factory import STATUS_ERROR, STATUS_STARTUP_ERROR
from redis.exceptions import RedisError

# Two wells. The factory DEFAULT_WIDTH includes the complete column.
DEFAULT_WIDTH = BOARD_W + 2 * layout.NODE_PADDING[0]
# Factory columns, plus the machine row and the gap above them.
DEFAULT_HEIGHT = _BOARD_HEIGHT + layout.ROW_H + layout.ITEM_SPACING[1]

_LIVE: dict[str, "CloudRemoteFE"] = {}


class CloudRemoteFE(CloudFactoryFE):
    """CloudFactory board plus the machine the next launch targets."""

    def __init__(self, *, machine: str = "") -> None:
        super().__init__()
        self.wire = remote_wire
        self._side_lamp = False
        self._machine = str(machine or "").strip()
        self._machines: list[str] = []
        self._updating_combo = False
        if not hasattr(self, "_layout"):
            self._layout = layout.LayoutScope()

    def _pin_node(self) -> str:
        return "cloud_remote"

    def _lamp_caption(self) -> str:
        return "machine"

    def _top_reserve(self) -> int:
        return layout.fitted_row_height(self._zoom) + self._px(layout.ITEM_SPACING[1])

    def _build_top(self) -> None:
        parent = self._top_parent
        if not parent or not dpg.does_item_exist(parent):
            parent = self._tag("board")
        if not dpg.does_item_exist(parent):
            parent = self._content_parent
        layout.list_row(
            parent,
            self._tag("remote_row"),
            [
                (
                    "combo",
                    layout.FLEX,
                    self._tag("remote_combo"),
                    {
                        "items": self._combo_items(),
                        "default_value": self._machine,
                        "callback": self._on_machine_changed,
                        "tooltip": "local machine",
                    },
                ),
                (
                    "lamp",
                    layout.LAMP,
                    self._tag("error_lamp_dl"),
                    {
                        "dot": self._tag("error_lamp"),
                        "tooltip": self._lamp_caption(),
                    },
                ),
            ],
            total=BOARD_W,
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
        # The parent board registers itself on the CloudFactory map. This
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
        sink = member_id_from_node(self._root_tag)
        if not sink or not rows:
            return rows
        try:
            raw = client.lrange(remote_wire.cloudqueue_key(sink), 0, -1)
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
        """A CloudFactory failure on the shared stream is not this board's."""
        bad = {STATUS_ERROR, STATUS_STARTUP_ERROR}
        self._has_error = any(row.status in bad for row in self._orders) or any(
            row.status in bad for row in self._live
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

    def _write_target(self, name: str) -> None:
        sink = member_id_from_node(self._root_tag)
        if not sink:
            return
        if not self._connect_redis():
            self._link_down = True
            return
        client = self._redis
        assert client is not None
        try:
            client.hset(remote_wire.cloudtarget_key(sink), mapping={"machine": name})
        except RedisError as exc:
            self._redis = None
            self._link_down = True
            self._report_error(f"Redis write failed: {exc}", exc)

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


def _fe(tag_prefix: str) -> Optional[CloudRemoteFE]:
    return _LIVE.get(tag_prefix)


def list_queued_orders(tag_prefix: str) -> list[dict[str, str]]:
    """LIST_QUEUED_ORDERS — orders waiting for a cloud agent."""
    fe = _fe(tag_prefix)
    return [] if fe is None else fe.list_queued_orders()


def list_running_cloud_agents(tag_prefix: str) -> list[dict[str, str]]:
    """LIST_RUNNING_CLOUD_AGENTS — agents that currently have a Cursor VM."""
    fe = _fe(tag_prefix)
    return [] if fe is None else fe.list_running_cloud_agents()


def abort_cloud_agent(tag_prefix: str, agent_id: str) -> bool:
    """ABORT_CLOUD_AGENT — cancel an agent_id from LIST_RUNNING_CLOUD_AGENTS."""
    fe = _fe(tag_prefix)
    return False if fe is None else fe.abort_cloud_agent(agent_id)


def remove_queued_order(tag_prefix: str, order_id: str) -> bool:
    """REMOVE_QUEUED_ORDER — refuse an order_id from LIST_QUEUED_ORDERS."""
    fe = _fe(tag_prefix)
    return False if fe is None else fe.remove_queued_order(order_id)


def read_parameters(tag_prefix: str) -> dict[str, str]:
    fe = _fe(tag_prefix)
    if fe is None:
        return {"MACHINE": ""}
    return {"MACHINE": fe._machine}


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[dict[str, str]] = None,
) -> None:
    """Module-level builder for FeSpec / SamDesk canvas hosting."""
    machine = ""
    if parameters:
        machine = str(parameters.get("MACHINE") or "")
    CloudRemoteFE(machine=machine).build_ui(
        parent, tag_prefix=tag_prefix, width=width, height=height
    )


def main() -> None:
    raise SystemExit(
        "CloudRemote FE is canvas-only. Drop it from the SamDesk Catalog."
    )


if __name__ == "__main__":
    main()
