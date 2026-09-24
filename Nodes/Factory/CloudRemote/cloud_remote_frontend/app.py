"""CloudRemote board: machine dropdown, queued orders, running agents, abort."""

from __future__ import annotations

from typing import Optional

import dearpygui.dearpygui as dpg
from cloud_factory_frontend.app import (
    DEFAULT_WIDTH,
    PAD,
    CloudFactoryFE,
    _tooltip,
)
from megadesk_contracts.cables import member_id_from_node
from megadesk_contracts.chrome import FRAME, NODE_BG, PAPER
from megadesk_contracts.wire import remote as remote_wire
from megadesk_contracts.wire.factory import STATUS_ERROR, STATUS_STARTUP_ERROR
from redis.exceptions import RedisError

COMBO_H = 24
# Matches the canvas node font, the combo's frame padding, and the node
# theme's vertical item gap. The font floors at 8, so a straight scale of
# COMBO_H under-reserves the machine row when the graph is zoomed out.
COMBO_FONT = 16
COMBO_PAD_Y = 4
ROW_GAP = 5
FONT_FLOOR = 8
DEFAULT_HEIGHT = 140 + COMBO_H + PAD

_LIVE: dict[str, "CloudRemoteFE"] = {}


class CloudRemoteFE(CloudFactoryFE):
    """CloudFactory board plus the machine the next launch targets."""

    def __init__(self, *, machine: str = "") -> None:
        super().__init__()
        self.wire = remote_wire
        self._side_lamp = False
        self._machine = str(machine or "").strip()
        self._machines: list[str] = []
        self._combo_w = 280
        self._updating_combo = False

    def _pin_node(self) -> str:
        return "cloud_remote"

    def _lamp_caption(self) -> str:
        return "machine"

    def _top_reserve(self) -> int:
        font = max(FONT_FLOOR, self._px(COMBO_FONT))
        return font + self._px(COMBO_PAD_Y) * 2 + self._px(ROW_GAP)

    def _measure(self, width: int, height: int) -> None:
        super()._measure(width, height)
        self._combo_w = max(1, self._width - self._lamp - self._pad)

    def _ensure_theme(self) -> None:
        super()._ensure_theme()
        theme = self._tag("board_theme")
        if getattr(self, "_combo_themed", False) or not dpg.does_item_exist(theme):
            return
        with dpg.theme_component(dpg.mvCombo, parent=theme):
            dpg.add_theme_color(dpg.mvThemeCol_FrameBg, FRAME)
            dpg.add_theme_color(dpg.mvThemeCol_FrameBgHovered, (32, 40, 56, 255))
            dpg.add_theme_color(dpg.mvThemeCol_FrameBgActive, (40, 52, 72, 255))
            dpg.add_theme_color(dpg.mvThemeCol_Text, PAPER)
            dpg.add_theme_color(dpg.mvThemeCol_PopupBg, NODE_BG)
            self._zoom_style(dpg.mvStyleVar_FrameRounding, 4)
            self._zoom_style(dpg.mvStyleVar_FramePadding, 6, 4)
        self._combo_themed = True

    def _build_top(self) -> None:
        with dpg.group(horizontal=True, tag=self._tag("remote_row")):
            dpg.add_combo(
                items=self._combo_items(),
                default_value=self._machine,
                width=self._combo_w,
                height_mode=dpg.mvComboHeight_Small,
                tag=self._tag("remote_combo"),
                callback=self._on_machine_changed,
            )
            dpg.bind_item_theme(self._tag("remote_combo"), self._tag("board_theme"))
            self._build_node_lamp()
        _tooltip(self._tag("remote_combo"), "local machine")
        if self._machine:
            self._write_target(self._machine)

    def _apply_sizes(self) -> None:
        super()._apply_sizes()
        tag = self._tag("remote_combo")
        if dpg.does_item_exist(tag):
            dpg.configure_item(tag, width=self._combo_w)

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
        except RedisError:
            self._redis = None
            self._link_down = True

    def _sync_machines(self) -> None:
        if self._redis is None:
            return
        try:
            raw = self._redis.hget(remote_wire.CLOUDMACHINES_KEY, "names")
        except RedisError:
            self._redis = None
            self._link_down = True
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
    """Module-level builder for FeSpec / MegaDesk canvas hosting."""
    machine = ""
    if parameters:
        machine = str(parameters.get("MACHINE") or "")
    CloudRemoteFE(machine=machine).build_ui(
        parent, tag_prefix=tag_prefix, width=width, height=height
    )


def main() -> None:
    raise SystemExit(
        "CloudRemote FE is canvas-only. Drop it from the MegaDesk Catalog."
    )


if __name__ == "__main__":
    main()
