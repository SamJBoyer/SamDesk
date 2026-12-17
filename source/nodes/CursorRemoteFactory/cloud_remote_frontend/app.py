"""Cursor Remote Factory view: remote dropdown, queued, running, and completed orders.

Logic lives in ``cloud_remote_model``: the lists (the queue in the back-end's
``CLOUDQUEUE`` order), the machine list, and the target machine it writes to
``CLOUDTARGET:<member_id>``. This module draws the model's state on the Cursor
Cloud Factory's board and forwards the dropdown (``choose_remote``) and the
public calls. Older names (``node._machine``, ``node._machines``) are
properties on the model.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from cloud_factory_frontend.app import (
    BOARD_HEIGHT as _BOARD_HEIGHT,
    FACTORY_BOARD_W,
    MAX_DEPTH_LIMIT,
    PARAM_MAX_DEPTH,
    CursorCloudFactoryFE,
    _clamp_depth,
)
from samdesk_contracts import redis_connect  # noqa: F401 - the model resolves it here (io_name)
from samdesk_ui import layout
from samdesk_contracts.wire.factory import STATUS_ERROR

from cloud_remote_model import PARAM_MACHINE, CursorRemoteFactoryModel

# Same three wells as the Cursor Cloud Factory, plus the remote row above them.
DEFAULT_WIDTH = FACTORY_BOARD_W + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = _BOARD_HEIGHT + layout.ROW_H + layout.ITEM_SPACING[1]

_LIVE: dict[str, "CursorRemoteFactoryFE"] = {}


class CursorRemoteFactoryFE(CursorCloudFactoryFE):
    """Cursor Cloud Factory board plus the remote the next launch targets."""

    model_class = CursorRemoteFactoryModel

    def __init__(
        self,
        *,
        machine: str = "",
        parameters: Optional[Mapping[str, str]] = None,
    ) -> None:
        values = dict(parameters or {})
        name = str(machine or "").strip()
        if name:
            values[PARAM_MACHINE] = name
        super().__init__(values)
        self._side_lamp = False
        self._updating_combo = False
        self._combo_drawn: Optional[tuple[tuple[str, ...], str]] = None

    # --- older names ---------------------------------------------------------------

    @property
    def _machine(self) -> str:
        return str(self.model.machine)

    @_machine.setter
    def _machine(self, value: str) -> None:
        self.hosted.poke(lambda model: model._remember_machine(str(value or "").strip()))

    @property
    def _machines(self) -> list[str]:
        return self.model.machines

    @_machines.setter
    def _machines(self, value: list[str]) -> None:
        def apply(model: Any) -> None:
            model.machines = [str(name) for name in value]
            model.changed()

        self.hosted.poke(apply)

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
            self._depth_drawn = self._max_depth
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
        self._combo_drawn = (tuple(self._combo_items()), self._machine)

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        _LIVE[tag_prefix] = self
        super().build_ui(parent, tag_prefix=tag_prefix, width=width, height=height)
        # The parent board registers itself on the CursorCloudFactory map. This
        # node answers the same methods, but only through its own map.
        from cloud_factory_frontend.app import _LIVE as factory_live

        factory_live.pop(self._root_tag, None)
        _LIVE[self._root_tag] = self

    def shutdown(self) -> None:
        super().shutdown()
        _LIVE.pop(self._root_tag, None)

    def render(self, state: dict[str, Any]) -> None:
        super().render(state)
        self._draw_combo()

    def _refresh_widgets(self) -> None:
        super()._refresh_widgets()
        parent = self._tag("queue_list")
        if not dpg.does_item_exist(parent):
            return
        for row in self._orders:
            tag = self._tag(f"queue_row_{row.order_id}")
            if dpg.does_item_exist(tag):
                dpg.move_item(tag, parent=parent)

    def _combo_items(self) -> list[str]:
        items = list(self._machines)
        if self._machine and self._machine not in items:
            items.insert(0, self._machine)
        return items or [""]

    def _draw_combo(self) -> None:
        """Put the model's machine list and choice on the dropdown when they change."""
        tag = self._tag("remote_combo")
        if not dpg.does_item_exist(tag):
            return
        wanted = (tuple(self._combo_items()), self._machine)
        if wanted == self._combo_drawn:
            return
        self._updating_combo = True
        try:
            dpg.configure_item(tag, items=list(wanted[0]))
            dpg.set_value(tag, wanted[1])
        finally:
            self._updating_combo = False
        self._combo_drawn = wanted

    def _on_machine_changed(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, user_data
        if self._updating_combo:
            return
        name = str(app_data or "").strip()
        if name == self._machine:
            return
        self.request("choose_remote", name=name)
        # A refused choice (a runner hosts this member) puts the model's back.
        self._combo_drawn = None
        self._draw_combo()

    def list_queued_orders(self) -> list[str]:
        return self.request("list_queued_orders")

    def list_running_cloud_agents(self) -> list[str]:
        return self.request("list_running_cloud_agents")

    def list_completed_orders(self) -> list[dict[str, str]]:
        return self.request("list_completed_orders")

    def get_completed_order_status(self, order_id: str) -> str:
        return str(self.request("get_completed_order_status", order_id=str(order_id or "")))

    def abort_cloud_agent(self, order_id: str) -> bool:
        return bool(self.request("abort_cloud_agent", order_id=str(order_id or "")))

    def _on_abort_live(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        order_id = next(
            (row.order_id for row in self._live if row.agent_id == self._selected_live),
            "",
        )
        if order_id:
            self.abort_cloud_agent(order_id)

    def list_available_remote(self) -> list[str]:
        return self.request("list_available_remote")

    def select_available_remote(self, remote_id: str) -> bool:
        return bool(self.request("select_available_remote", remote_id=str(remote_id or "")))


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


def list_completed_orders(tag_prefix: str) -> list[dict[str, str]]:
    """list_completed_orders — orders that finished, failed, or were cancelled, with their PR URL and issue."""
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


def choose_remote(tag_prefix: str, name: str) -> bool:
    """The dropdown's view input (not public API)."""
    fe = _fe(tag_prefix)
    return False if fe is None else bool(fe.request("choose_remote", name=name))


def set_max_depth(tag_prefix: str, depth: int) -> int:
    """The depth field's view input (not public API)."""
    fe = _fe(tag_prefix)
    return _clamp_depth(depth) if fe is None else int(fe.request("set_max_depth", depth=depth))


def read_parameters(tag_prefix: str) -> dict[str, str]:
    fe = _fe(tag_prefix)
    out = {"MACHINE": "" if fe is None else fe._machine}
    if fe is not None and dpg.does_item_exist(f"{tag_prefix}::max_depth"):
        fe._forward_depth_edit()
        out[PARAM_MAX_DEPTH] = str(fe._max_depth)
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
        node._poll = lambda force=False: None
        node._orders = list(queued[state])
        node._live = list(running[state])
        node._completed = list(completed[state])
        node._dismissed = set()
        node._machines = ["devbox", "laptop"]
        node._machine = "devbox"
        node._link_down = False
        node._has_error = False
        node._selected_queue = node._orders[0].order_id if node._orders else ""
        node._selected_live = node._live[0].agent_id if node._live else ""
        node._selected_complete = node._completed[0].order_id if node._completed else ""
        node._draw_combo()
        node._refresh_widgets()

    return {"feed": feed}


def main() -> None:
    raise SystemExit(
        "CursorRemoteFactory FE is canvas-only. Drop it from the SamDesk Catalog."
    )


if __name__ == "__main__":
    main()
