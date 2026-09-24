"""CloudFactory canvas board — queued orders, running agents, abort."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

import dearpygui.dearpygui as dpg
import redis
from megadesk_contracts import (
    frame_pump,
    redis_connect,
    resolve_redis_url,
)
from megadesk_contracts.cables import add_work_pin, current_graph, member_id_from_node
from megadesk_contracts.chrome import (
    BUTTON,
    FRAME,
    MUTED,
    NODE_BG,
    PAPER,
    SIGNAL,
    STATUS_LIVE,
    STATUS_OFF,
    STATUS_WARN,
    mix_rgba,
)
from megadesk_contracts.wire import cloud as wire
from megadesk_contracts.wire import work as work_wire
from megadesk_contracts.zoom import scaled_size, snap_style
from megadesk_contracts.wire.factory import (
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_STARTUP_ERROR,
    TERMINAL_STATUSES,
    is_terminal,
)
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError

POLL_INTERVAL_SEC = 1.5
WORK_RECENT = 12
FINISHED_RECENT = 12
HASH_SCAN_COUNT = 100
LAMP_BLINK_SEC = 0.45
LAMP_PULSE_SEC = 1.1
TICKET_H = 32
HEADER_H = 20
ABORT_H = 22
LAMP = 16
PAD = 8
LIST_PAD_X = 6
ROW_PAD_X = 4
ROW_PAD_Y = 2
LAMP_GAP = 4
LAMP_SLACK = 6
DEFAULT_SLOTS = 2
DEFAULT_WIDTH = 440
DEFAULT_HEIGHT = HEADER_H + DEFAULT_SLOTS * TICKET_H + ABORT_H + PAD * 3

COLOR_OK = STATUS_LIVE
COLOR_ERR = STATUS_WARN
COLOR_DIM = MUTED
COLOR_BLUE = SIGNAL
COLOR_BLUE_DIM = STATUS_OFF

LAMP_ERROR = True
LAMP_STARTING = "starting"
LAMP_OK = False

_LIVE: dict[str, "CloudFactoryFE"] = {}


def _fit_title(title: str, max_chars: int) -> str:
    text = (title or "").strip() or "untitled"
    limit = max(8, int(max_chars))
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _tooltip(parent: str, text: str, *, text_tag: str = "") -> None:
    if not dpg.does_item_exist(parent):
        return
    with dpg.tooltip(parent):
        if text_tag:
            dpg.add_text(text, wrap=240, tag=text_tag)
        else:
            dpg.add_text(text, wrap=240)


def _lamp_tip(kind: str, status: str) -> str:
    if kind != "queue":
        return status or "running"
    if status in {STATUS_ERROR, STATUS_STARTUP_ERROR}:
        return "died"
    if status == STATUS_CANCELLED:
        return "cancelled"
    if not status:
        return "in progress"
    return "ready"


@dataclass
class OrderRow:
    order_id: str
    title: str
    status: str


@dataclass
class LiveRow:
    agent_id: str
    order_id: str
    title: str
    status: str


class CloudFactoryFE:
    """Two-column factory board: queued work, running agents, abort."""

    def __init__(self) -> None:
        self.redis_url = resolve_redis_url()
        self._root_tag = "primary"
        self._content_parent = ""
        self._frame_registered = False
        self._last_poll = 0.0
        self._has_error = False
        self._link_down = False
        self._starting = False
        self._redis: Optional[redis.Redis] = None
        self._orders: list[OrderRow] = []
        self._live: list[LiveRow] = []
        self._selected_queue = ""
        self._selected_live = ""
        self._col_w = 176
        self._title_w = 140
        self._list_h = DEFAULT_SLOTS * TICKET_H
        self._width = DEFAULT_WIDTH
        self._height = DEFAULT_HEIGHT
        self._zoom = 1.0
        self._style_zoom: list[tuple[object, float, float | None]] = []
        self._lamp = LAMP
        self._pad = PAD
        self._ticket_h = TICKET_H
        self._abort_h = ABORT_H
        self._inner_h = max(1, TICKET_H - 12)
        self.wire = wire
        self._side_lamp = False

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def _px(self, base: float) -> int:
        """Design pixels at the current graph zoom. Never floors above 1."""
        return scaled_size(base, self._zoom)

    def _dot_radius(self, box: int) -> float:
        radius = float(self._px(6))
        limit = max(1.0, (float(box) / 2.0) - 1.0)
        return max(1.0, min(radius, limit))

    def _zoom_style(self, target, x, y=None):
        if y is None:
            item = dpg.add_theme_style(target, x)
            self._style_zoom.append((item, float(x), None))
        else:
            item = dpg.add_theme_style(target, x, y)
            self._style_zoom.append((item, float(x), float(y)))
        return item

    def _apply_style_zoom(self) -> None:
        zoom = self._zoom
        for item, x, y in self._style_zoom:
            if not dpg.does_item_exist(item):
                continue
            if y is None:
                snapped = snap_style(x * zoom, x)
                dpg.set_value(item, [snapped, snapped])
            else:
                dpg.set_value(
                    item,
                    [snap_style(x * zoom, x), snap_style(y * zoom, y)],
                )

    def _connect_redis(self) -> bool:
        if self._redis is not None:
            try:
                self._redis.ping()
                return True
            except (RedisConnectionError, RedisTimeoutError, OSError, RedisError):
                self._redis = None
        try:
            client = redis_connect(
                self.redis_url,
                socket_connect_timeout=1.5,
                socket_timeout=2.0,
            )
            client.ping()
            self._redis = client
            return True
        except (RedisConnectionError, RedisTimeoutError, OSError, RedisError, ValueError):
            self._redis = None
            return False

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        self._root_tag = tag_prefix
        self._content_parent = parent
        self._measure(width, height)
        self._ensure_theme()

        with dpg.group(parent=parent, tag=self._tag("board")):
            self._build_top()
            with dpg.group(horizontal=True):
                if self._side_lamp:
                    self._build_node_lamp()
                self._build_column(
                    kind="queue",
                    heading="queued",
                    list_tag="queue_list",
                    button_tag="reject_btn",
                    button_tip="remove queued order",
                    callback=self._on_remove_queued,
                )
                self._build_column(
                    kind="live",
                    heading="running",
                    list_tag="live_list",
                    button_tag="abort_btn",
                    button_tip="abort cloud agent",
                    callback=self._on_abort_live,
                )

        pin = add_work_pin(tag_prefix, role="in", node=self._pin_node())
        siblings = dpg.get_item_children(tag_prefix, slot=1) or []
        if siblings and siblings[0] != pin:
            dpg.move_item(pin, parent=tag_prefix, before=siblings[0])
        dpg.set_item_user_data(parent, self._attach())
        self._poll(force=True)
        if not self._frame_registered:
            frame_pump.register(self._on_frame)
            self._frame_registered = True
        _LIVE[tag_prefix] = self

    def _pin_node(self) -> str:
        return "cloud_factory"

    def _lamp_caption(self) -> str:
        return "factory"

    def _top_reserve(self) -> int:
        return 0

    def _build_top(self) -> None:
        return

    def _build_node_lamp(self) -> None:
        with dpg.group(tag=self._tag("error_lamp_hit")):
            with dpg.drawlist(
                width=self._lamp, height=self._lamp, tag=self._tag("error_lamp_dl")
            ):
                dpg.draw_circle(
                    (self._lamp / 2, self._lamp / 2),
                    self._dot_radius(self._lamp),
                    fill=COLOR_DIM,
                    color=COLOR_DIM,
                    tag=self._tag("error_lamp"),
                )
        _tooltip(self._tag("error_lamp_hit"), self._lamp_caption())

    def _build_column(
        self,
        *,
        kind: str,
        heading: str,
        list_tag: str,
        button_tag: str,
        button_tip: str,
        callback,
    ) -> None:
        with dpg.group(tag=self._tag(f"{kind}_col")):
            dpg.add_text(heading, color=COLOR_DIM, tag=self._tag(f"{kind}_heading"))
            _tooltip(
                self._tag(f"{kind}_heading"),
                heading,
                text_tag=self._tag(f"{kind}_heading_tip"),
            )
            dpg.add_child_window(
                tag=self._tag(list_tag),
                width=self._col_w,
                height=self._list_h,
                border=True,
                no_scrollbar=False,
            )
            dpg.bind_item_theme(self._tag(list_tag), self._tag("board_theme"))
            dpg.add_button(
                label="abort",
                width=self._col_w,
                height=self._abort_h,
                tag=self._tag(button_tag),
                callback=callback,
            )
            dpg.bind_item_theme(self._tag(button_tag), self._tag("board_theme"))
            _tooltip(
                self._tag(list_tag),
                heading,
                text_tag=self._tag(f"{kind}_list_tip"),
            )
            _tooltip(self._tag(button_tag), button_tip)

    def _ensure_theme(self) -> None:
        theme = self._tag("board_theme")
        if dpg.does_item_exist(theme):
            return
        with dpg.theme(tag=theme):
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, BUTTON)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (44, 62, 84, 255))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (20, 140, 160, 255))
                dpg.add_theme_color(dpg.mvThemeCol_Text, PAPER)
                self._zoom_style(dpg.mvStyleVar_FrameRounding, 4)
                self._zoom_style(dpg.mvStyleVar_FramePadding, 6, 4)
            with dpg.theme_component(dpg.mvChildWindow):
                dpg.add_theme_color(dpg.mvThemeCol_ChildBg, NODE_BG)
                dpg.add_theme_color(dpg.mvThemeCol_Border, FRAME)
                self._zoom_style(dpg.mvStyleVar_WindowPadding, LIST_PAD_X, 4)
                self._zoom_style(dpg.mvStyleVar_ItemSpacing, 4, 4)
                self._zoom_style(dpg.mvStyleVar_FrameRounding, 4)
                self._zoom_style(dpg.mvStyleVar_ChildRounding, 4)
        row_theme = self._tag("row_theme")
        if not dpg.does_item_exist(row_theme):
            with dpg.theme(tag=row_theme):
                with dpg.theme_component(dpg.mvChildWindow):
                    dpg.add_theme_color(dpg.mvThemeCol_ChildBg, NODE_BG)
                    self._zoom_style(dpg.mvStyleVar_WindowPadding, ROW_PAD_X, ROW_PAD_Y)
                    self._zoom_style(dpg.mvStyleVar_ItemSpacing, LAMP_GAP, 2)
                    self._zoom_style(dpg.mvStyleVar_ChildRounding, 4)
                    dpg.add_theme_style(dpg.mvStyleVar_ChildBorderSize, 0)
                    dpg.add_theme_style(dpg.mvStyleVar_ScrollbarSize, 0)
        selected = self._tag("ticket_selected")
        if dpg.does_item_exist(selected):
            return
        with dpg.theme(tag=selected):
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, (28, 48, 72, 255))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (36, 70, 96, 255))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (20, 140, 160, 255))
                dpg.add_theme_color(dpg.mvThemeCol_Text, PAPER)
                self._zoom_style(dpg.mvStyleVar_FrameRounding, 4)
                self._zoom_style(dpg.mvStyleVar_FramePadding, 6, 4)

    def _measure(self, width: int, height: int) -> None:
        """Fit columns, tickets, and buttons inside the scaled content box.

        Width, row height, lamps, and padding follow the graph zoom so the
        two columns and the abort buttons stay inside the node.
        """
        self._width = max(int(width), 1)
        self._height = max(int(height), 1)
        self._lamp = self._px(LAMP)
        self._pad = self._px(PAD)
        self._ticket_h = self._px(TICKET_H)
        self._abort_h = self._px(ABORT_H)
        self._inner_h = max(1, self._ticket_h - self._px(12))
        # PAD matches the node theme's horizontal item spacing. A side lamp
        # shares one row with both columns, so that row has two gaps.
        gap = self._pad
        gutter = self._lamp + gap * 2 if self._side_lamp else gap
        cols = max(self._width - gutter, 2)
        self._col_w = max(1, cols // 2)
        self._title_w = max(
            1,
            self._col_w
            - self._lamp
            - self._px(LIST_PAD_X) * 2
            - self._px(ROW_PAD_X) * 2
            - self._px(LAMP_GAP)
            - self._px(LAMP_SLACK),
        )
        self._list_h = max(
            1,
            self._height
            - self._px(HEADER_H)
            - self._abort_h
            - self._pad * 2
            - self._top_reserve(),
        )

    def _apply_sizes(self) -> None:
        for suffix in ("queue_list", "live_list"):
            tag = self._tag(suffix)
            if dpg.does_item_exist(tag):
                dpg.configure_item(tag, width=self._col_w, height=self._list_h)
        for suffix in ("reject_btn", "abort_btn"):
            tag = self._tag(suffix)
            if dpg.does_item_exist(tag):
                dpg.configure_item(tag, width=self._col_w, height=self._abort_h)
        self._size_node_lamp()
        for row in self._orders:
            self._size_ticket("queue", row.order_id)
        for row in self._live:
            self._size_ticket("live", row.agent_id)

    def _size_node_lamp(self) -> None:
        drawlist = self._tag("error_lamp_dl")
        lamp = self._tag("error_lamp")
        if dpg.does_item_exist(drawlist):
            dpg.configure_item(drawlist, width=self._lamp, height=self._lamp)
        if dpg.does_item_exist(lamp):
            dpg.configure_item(
                lamp,
                center=(self._lamp / 2, self._lamp / 2),
                radius=self._dot_radius(self._lamp),
            )

    def _size_ticket(self, kind: str, key: str) -> None:
        row = self._tag(f"{kind}_row_{key}")
        title = self._tag(f"{kind}_title_{key}")
        lamp_dl = self._tag(f"{kind}_lamp_dl_{key}")
        lamp = self._tag(f"{kind}_lamp_{key}")
        if dpg.does_item_exist(row):
            dpg.configure_item(row, width=-1, height=self._ticket_h)
        if dpg.does_item_exist(title):
            dpg.configure_item(title, width=self._title_w, height=self._inner_h)
        if dpg.does_item_exist(lamp_dl):
            dpg.configure_item(lamp_dl, width=self._lamp, height=self._inner_h)
        if dpg.does_item_exist(lamp):
            dpg.configure_item(
                lamp,
                center=(self._lamp / 2, self._inner_h / 2),
                radius=self._dot_radius(min(self._lamp, self._inner_h)),
            )

    def _apply_zoom(self, zoom: float) -> None:
        self._zoom = float(zoom)
        content = self._content_parent
        if not content or not dpg.does_item_exist(content):
            return
        cfg = dpg.get_item_configuration(content)
        self._measure(int(cfg.get("width") or self._width), int(cfg.get("height") or self._height))
        self._apply_style_zoom()
        self._apply_sizes()
        self._paint_tickets()

    def _attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            bus.attach(key, apply_zoom=self._apply_zoom)

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def _on_frame(self) -> None:
        if not dpg.does_item_exist(self._root_tag):
            return
        self._poll()
        if self._starting or self._live:
            self._paint_lamps()

    def shutdown(self) -> None:
        if self._frame_registered:
            frame_pump.unregister(self._on_frame)
            self._frame_registered = False
        self._redis = None
        _LIVE.pop(self._root_tag, None)

    def list_queued_orders(self) -> list[dict[str, str]]:
        return [
            {"order_id": row.order_id, "title": row.title, "status": row.status}
            for row in self._orders
        ]

    def list_running_cloud_agents(self) -> list[dict[str, str]]:
        return [
            {
                "agent_id": row.agent_id,
                "order_id": row.order_id,
                "title": row.title,
                "status": row.status,
            }
            for row in self._live
        ]

    def remove_queued_order(self, order_id: str) -> bool:
        order_id = str(order_id or "").strip()
        row = next((item for item in self._orders if item.order_id == order_id), None)
        if row is None or not order_id:
            return False
        if row.status in TERMINAL_STATUSES:
            return False
        agent_id = next(
            (live.agent_id for live in self._live if live.order_id == order_id),
            "",
        )
        return self._cancel(order_id, agent_id)

    def abort_cloud_agent(self, agent_id: str) -> bool:
        agent_id = str(agent_id or "").strip()
        row = next((item for item in self._live if item.agent_id == agent_id), None)
        if row is None:
            return False
        return self._cancel(row.order_id, agent_id)

    def _cancel(self, order_id: str, agent_id: str = "") -> bool:
        if not self._connect_redis():
            self._link_down = True
            self._paint_lamps()
            return False
        client = self._redis
        assert client is not None
        try:
            client.xadd(
                self.wire.CLOUDFINISHED_STREAM,
                self.wire.cloudfinished_fields(
                    order_id=order_id,
                    status=self.wire.STATUS_CANCELLED,
                    agent_id=agent_id,
                ),
            )
        except RedisError:
            self._redis = None
            self._has_error = True
            self._link_down = True
            self._paint_lamps()
            return False
        self._poll(force=True)
        return True

    def _on_remove_queued(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.remove_queued_order(self._selected_queue)

    def _on_abort_live(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.abort_cloud_agent(self._selected_live)

    def _on_ticket_pressed(self, sender, app_data=None, user_data=None) -> None:
        _ = sender, app_data
        if not isinstance(user_data, tuple) or len(user_data) != 2:
            return
        kind, key = user_data
        if kind == "queue":
            self._selected_queue = str(key)
        elif kind == "live":
            self._selected_live = str(key)
        self._paint_selection()

    def _scan_runs(self, client: redis.Redis) -> dict[str, dict[str, str]]:
        runs: dict[str, dict[str, str]] = {}
        try:
            for key in client.scan_iter(
                match=f"{self.wire.CLOUDRUN_PREFIX}*", count=HASH_SCAN_COUNT
            ):
                try:
                    agent_id = self.wire.agent_id_from_key(key)
                    parsed = self.wire.parse_cloudrun(client.hgetall(key))
                except ValueError:
                    continue
                runs[agent_id] = parsed
        except RedisError:
            return {}
        return runs

    def _finished_by_order(self, client: redis.Redis) -> dict[str, dict[str, str]]:
        try:
            entries = client.xrevrange(self.wire.CLOUDFINISHED_STREAM, count=FINISHED_RECENT)
        except RedisError:
            return {}
        by_order: dict[str, dict[str, str]] = {}
        for _entry_id, fields in entries:
            try:
                parsed = self.wire.parse_cloudfinished(fields)
            except ValueError:
                continue
            by_order.setdefault(parsed["order_id"], parsed)
        return by_order

    def _queued_from_work(
        self,
        client: redis.Redis,
        live_by_order: dict[str, dict[str, str]],
        finished_by_order: dict[str, dict[str, str]],
        handed_off: set[str],
    ) -> list[OrderRow]:
        sink_id = member_id_from_node(self._root_tag)
        try:
            hashes = work_wire.list_work(client, sink_id=sink_id)
        except RedisError:
            return []
        if sink_id:
            extras = [
                fields
                for fields in work_wire.list_work(client)
                if not str(fields.get("sink_id") or "").strip()
            ]
            seen = {str(item.get("order_id") or "") for item in hashes}
            for fields in extras:
                oid = str(fields.get("order_id") or "")
                if oid and oid not in seen:
                    hashes.append(fields)
                    seen.add(oid)
        hashes = hashes[:WORK_RECENT]
        rows: list[OrderRow] = []
        for fields in hashes:
            try:
                parsed = work_wire.cloud_order_from_work(fields)
            except ValueError:
                order_id = str(fields.get("order_id") or "")
                rows.append(OrderRow(order_id=order_id, title="untitled", status=""))
                continue
            order_id = parsed["order_id"]
            if order_id in handed_off:
                continue
            live = live_by_order.get(order_id) or {}
            if live:
                continue
            done = finished_by_order.get(order_id) or {}
            status = str(done.get("status") or "")
            pr_url = str(done.get("pr_url") or "")
            if pr_url and status not in {
                self.wire.STATUS_ERROR,
                self.wire.STATUS_CANCELLED,
                self.wire.STATUS_STARTUP_ERROR,
            }:
                continue
            rows.append(
                OrderRow(order_id=order_id, title=parsed["title"], status=status)
            )
        return rows

    def _live_from_runs(
        self,
        runs: dict[str, dict[str, str]],
        finished_by_order: dict[str, dict[str, str]],
    ) -> list[LiveRow]:
        rows: list[LiveRow] = []
        for agent_id, run in runs.items():
            status = run["status"]
            done = finished_by_order.get(run["order_id"]) or {}
            if is_terminal(status) or run["pr_url"]:
                continue
            if done.get("status") in TERMINAL_STATUSES:
                continue
            rows.append(
                LiveRow(
                    agent_id=agent_id,
                    order_id=run["order_id"],
                    title=run["title"],
                    status=status,
                )
            )
        rows.sort(key=lambda r: (r.status, r.agent_id))
        return rows

    def _poll(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_poll) < POLL_INTERVAL_SEC:
            return
        self._last_poll = now

        if not self._connect_redis():
            self._orders = []
            self._live = []
            self._has_error = True
            self._link_down = True
            self._starting = False
            self._refresh_widgets()
            return

        client = self._redis
        assert client is not None

        try:
            runs = self._scan_runs(client)
            finished = self._finished_by_order(client)
            handed_off = {
                run["order_id"]
                for run in runs.values()
                if run["pr_url"]
                and run["status"]
                not in {
                    self.wire.STATUS_ERROR,
                    self.wire.STATUS_CANCELLED,
                    self.wire.STATUS_STARTUP_ERROR,
                }
            }
            live_by_order = {
                run["order_id"]: run
                for run in runs.values()
                if not is_terminal(run["status"])
                and not run["pr_url"]
                and (finished.get(run["order_id"]) or {}).get("status")
                not in TERMINAL_STATUSES
            }
            self._orders = self._queued_from_work(
                client, live_by_order, finished, handed_off
            )
            self._live = self._live_from_runs(runs, finished)
            self._has_error = any(
                done.get("status") in {self.wire.STATUS_ERROR, self.wire.STATUS_STARTUP_ERROR}
                for done in finished.values()
            ) or any(
                run.get("status") in {self.wire.STATUS_ERROR, self.wire.STATUS_STARTUP_ERROR}
                for run in runs.values()
            )
            self._starting = any(not row.status for row in self._orders)
            self._link_down = False
        except RedisError:
            self._redis = None
            self._has_error = True
            self._link_down = True
            self._starting = False

        self._refresh_widgets()

    def _lamp_state(self) -> object:
        if self._has_error:
            return LAMP_ERROR
        if self._starting:
            return LAMP_STARTING
        return LAMP_OK

    def _node_lamp_color(self) -> tuple[int, int, int, int]:
        if self._has_error:
            return COLOR_ERR
        if self._starting:
            return self._blink(fast=True)
        if self._live:
            return self._blink(fast=False)
        return COLOR_DIM

    def _blink(self, *, fast: bool) -> tuple[int, int, int, int]:
        if fast:
            on = int(time.monotonic() / LAMP_BLINK_SEC) % 2 == 0
            return COLOR_BLUE if on else COLOR_BLUE_DIM
        phase = (time.monotonic() / LAMP_PULSE_SEC) % 1.0
        t = 0.35 + 0.65 * abs(1.0 - 2.0 * phase)
        return mix_rgba(COLOR_BLUE_DIM, COLOR_BLUE, t)

    def _ticket_lamp_color(self, status: str, *, live: bool) -> tuple[int, int, int, int]:
        if status in {self.wire.STATUS_ERROR, self.wire.STATUS_STARTUP_ERROR, self.wire.STATUS_CANCELLED}:
            return COLOR_ERR
        if live:
            return self._blink(fast=False) if status == self.wire.STATUS_RUNNING else COLOR_OK
        if not status:
            return self._blink(fast=True)
        return COLOR_OK

    def _paint_lamp(self, tag: str, color: tuple[int, int, int, int], state: object) -> None:
        if not dpg.does_item_exist(tag):
            return
        dpg.configure_item(tag, fill=color, color=color)
        dpg.set_item_user_data(tag, state)

    def _paint_link(self) -> None:
        """Column labels carry a lost Redis link. Row lamps stay per order."""
        color = COLOR_ERR if self._link_down else COLOR_DIM
        for kind, label in (("queue", "queued"), ("live", "running")):
            heading = self._tag(f"{kind}_heading")
            if dpg.does_item_exist(heading):
                dpg.configure_item(heading, color=color)
            tip = "offline" if self._link_down else label
            for suffix in (f"{kind}_heading_tip", f"{kind}_list_tip"):
                tag = self._tag(suffix)
                if dpg.does_item_exist(tag):
                    dpg.set_value(tag, tip)

    def _paint_lamps(self) -> None:
        self._paint_link()
        self._paint_lamp(self._tag("error_lamp"), self._node_lamp_color(), self._lamp_state())
        for row in self._orders:
            self._paint_lamp(
                self._tag(f"queue_lamp_{row.order_id}"),
                self._ticket_lamp_color(row.status, live=False),
                row.status or LAMP_STARTING,
            )
        for row in self._live:
            self._paint_lamp(
                self._tag(f"live_lamp_{row.agent_id}"),
                self._ticket_lamp_color(row.status, live=True),
                row.status,
            )

    def _refresh_widgets(self) -> None:
        self._sync_column(
            "queue",
            [row.order_id for row in self._orders],
            [(row.order_id, row.title, row.status) for row in self._orders],
        )
        self._sync_column(
            "live",
            [row.agent_id for row in self._live],
            [(row.agent_id, row.title, row.status) for row in self._live],
        )
        if self._selected_queue not in {row.order_id for row in self._orders}:
            self._selected_queue = self._orders[0].order_id if self._orders else ""
        if self._selected_live not in {row.agent_id for row in self._live}:
            self._selected_live = self._live[0].agent_id if self._live else ""
        self._paint_tickets()
        self._paint_selection()
        self._paint_lamps()

    def _sync_column(
        self, kind: str, keys: list[str], rows: list[tuple[str, str, str]]
    ) -> None:
        parent = self._tag("queue_list" if kind == "queue" else "live_list")
        if not dpg.does_item_exist(parent):
            return
        wanted = set(keys)
        children = list(dpg.get_item_children(parent, slot=1) or [])
        for child in children:
            alias = str(dpg.get_item_alias(child) or "")
            prefix = f"{self._root_tag}::{kind}_row_"
            key = alias[len(prefix) :] if alias.startswith(prefix) else ""
            if key not in wanted:
                dpg.delete_item(child)
        for key, title, status in rows:
            self._ensure_ticket(kind, key, title, status)

    def _ensure_ticket(self, kind: str, key: str, title: str, status: str) -> None:
        parent = self._tag("queue_list" if kind == "queue" else "live_list")
        row_tag = self._tag(f"{kind}_row_{key}")
        title_tag = self._tag(f"{kind}_title_{key}")
        lamp_tag = self._tag(f"{kind}_lamp_{key}")
        lamp_dl = self._tag(f"{kind}_lamp_dl_{key}")
        label = _fit_title(title, max(8, self._title_w // 7))
        tip = _lamp_tip(kind, status)
        tip_tag = self._tag(f"{kind}_lamp_tip_{key}")
        if dpg.does_item_exist(row_tag):
            if dpg.does_item_exist(title_tag):
                dpg.configure_item(title_tag, label=label)
                dpg.set_item_user_data(title_tag, (kind, key))
            if dpg.does_item_exist(tip_tag):
                dpg.set_value(tip_tag, tip)
            return
        with dpg.child_window(
            parent=parent,
            tag=row_tag,
            width=-1,
            height=self._ticket_h,
            border=False,
            no_scrollbar=True,
            no_scroll_with_mouse=True,
        ):
            dpg.bind_item_theme(row_tag, self._tag("row_theme"))
            with dpg.group(horizontal=True):
                lamp_hit = self._tag(f"{kind}_lamp_hit_{key}")
                with dpg.group(tag=lamp_hit):
                    with dpg.drawlist(width=self._lamp, height=self._inner_h, tag=lamp_dl):
                        dpg.draw_circle(
                            (self._lamp / 2, self._inner_h / 2),
                            self._dot_radius(min(self._lamp, self._inner_h)),
                            fill=COLOR_DIM,
                            color=COLOR_DIM,
                            tag=lamp_tag,
                        )
                dpg.add_button(
                    label=label,
                    width=self._title_w,
                    height=self._inner_h,
                    tag=title_tag,
                    user_data=(kind, key),
                    callback=self._on_ticket_pressed,
                )
                dpg.bind_item_theme(title_tag, self._tag("board_theme"))
            _tooltip(title_tag, title.strip() or "untitled")
            if dpg.does_item_exist(lamp_hit):
                with dpg.tooltip(lamp_hit):
                    dpg.add_text(tip, wrap=240, tag=tip_tag)

    def _paint_tickets(self) -> None:
        for row in self._orders:
            title = self._tag(f"queue_title_{row.order_id}")
            if dpg.does_item_exist(title):
                dpg.configure_item(
                    title, label=_fit_title(row.title, max(8, self._title_w // 7))
                )
            self._size_ticket("queue", row.order_id)
        for row in self._live:
            title = self._tag(f"live_title_{row.agent_id}")
            if dpg.does_item_exist(title):
                dpg.configure_item(
                    title, label=_fit_title(row.title, max(8, self._title_w // 7))
                )
            self._size_ticket("live", row.agent_id)

    def _paint_selection(self) -> None:
        selected = self._tag("ticket_selected")
        board = self._tag("board_theme")
        for row in self._orders:
            tag = self._tag(f"queue_title_{row.order_id}")
            if dpg.does_item_exist(tag):
                dpg.bind_item_theme(
                    tag, selected if row.order_id == self._selected_queue else board
                )
        for row in self._live:
            tag = self._tag(f"live_title_{row.agent_id}")
            if dpg.does_item_exist(tag):
                dpg.bind_item_theme(
                    tag, selected if row.agent_id == self._selected_live else board
                )


def _fe(tag_prefix: str) -> Optional[CloudFactoryFE]:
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


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
) -> None:
    """Module-level builder for FeSpec / MegaDesk canvas hosting."""
    CloudFactoryFE().build_ui(
        parent, tag_prefix=tag_prefix, width=width, height=height
    )


def main() -> None:
    raise SystemExit(
        "CloudFactory FE is canvas-only. Drop it from the MegaDesk Catalog."
    )


if __name__ == "__main__":
    main()
