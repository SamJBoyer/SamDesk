"""CursorCloudFactory canvas board — queued orders, running agents, completed orders."""

from __future__ import annotations

import logging
import os
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
import redis
from samdesk_contracts import (
    clear_fe_error,
    coerce_parameters,
    log_fe_error,
    redis_connect,
    resolve_redis_url,
)
from samdesk_ui import frame_pump, layout
from samdesk_ui.cables import add_where_pin, current_graph, member_id_from_node
from samdesk_contracts.chrome import (
    BUTTON,
    FRAME,
    MUTED,
    NODE_BG,
    PAPER,
    STATUS_FAIL,
    STATUS_OFF,
    STATUS_OK,
    STATUS_PENDING,
    mix_rgba,
)
from samdesk_contracts.wire import cloud as wire
from samdesk_contracts.wire import work as work_wire
from samdesk_ui.zoom import scaled_size, snap_style
from .open_pull import install_open_hook, write_open_signal
from samdesk_contracts.wire.factory import (
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_FINISHED,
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
PAD = 8
DEFAULT_SLOTS = 2
# Graph parameter; declared in parameters.yaml. Each well reserves this many
# rows, then scrolls. Default matches the two-slot board.
PARAM_MAX_DEPTH = "MAX_DEPTH"
DEFAULT_DEPTH = DEFAULT_SLOTS
MAX_DEPTH_LIMIT = 20
# Three wells: queued, running, complete. CursorRemoteFactory uses this width too.
COL_W = layout.W_M
FACTORY_BOARD_W = COL_W * 3 + layout.ITEM_SPACING[0] * 2
DEFAULT_WIDTH = FACTORY_BOARD_W + 2 * layout.NODE_PADDING[0]
# Column stack only. CursorRemoteFactory adds its machine row on top of this.
BOARD_HEIGHT = (
    layout.ROW_H
    + layout.well_height(DEFAULT_SLOTS)
    + layout.ROW_H
    + 2 * layout.ITEM_SPACING[1]
    + 2 * layout.NODE_PADDING[1]
)
# Depth row sits above the columns.
DEFAULT_HEIGHT = BOARD_HEIGHT + layout.ROW_H + layout.ITEM_SPACING[1]

COLOR_OK = STATUS_OK
COLOR_ERR = STATUS_FAIL
COLOR_DIM = MUTED
ELLIPSIS = "…"

LAMP_ERROR = True
LAMP_STARTING = "starting"
LAMP_OK = False

_LOG = logging.getLogger("CursorCloudFactory.frontend")
_LIVE: dict[str, "CursorCloudFactoryFE"] = {}
# The Selkies page opens the tab. These stay module-level because both boards
# share one page and one signal file.
_HOOK_READY = False
_HOOK_FRESH = False
_SIGNAL_OK = True
_ARMED_URL = ""
_ARMED_BY = ""
_CLICK_SEQ = 0
_CLICK_URL = ""
_CLICK_STAMP = 0


def _browser_url(url: str) -> str:
    """An http(s) link with a host, or empty.

    Other schemes stay closed, and so does a link that carries credentials.
    """
    target = str(url or "").strip()
    try:
        parsed = urllib.parse.urlparse(target)
    except ValueError:
        return ""
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return ""
    if parsed.username or parsed.password:
        return ""
    return target


def _open_pull_request(url: str) -> bool:
    """Open a pull request. False when ``url`` is not a link."""
    target = _browser_url(url)
    if not target:
        return False
    _launch_browser(target)
    return True


def _web_root() -> Optional[Path]:
    """The Selkies page directory, when this process is the one serving it.

    Pytest sets ``PYTEST_CURRENT_TEST``. A test only sees a page when it
    points ``SAMDESK_OPEN_ROOT`` at a temporary one, so a run inside the
    operator image does not rewrite the live page.
    """
    if os.environ.get("PYTEST_CURRENT_TEST"):
        raw = os.environ.get("SAMDESK_OPEN_ROOT", "")
    else:
        raw = os.environ.get("SELKIES_WEB_ROOT", "/opt/selkies_web")
    if not raw:
        return None
    root = Path(raw)
    if (root / "index.html").is_file():
        return root
    return None


def _publish_signal() -> bool:
    """Write the current hover and click. False when the page file cannot be written."""
    global _SIGNAL_OK
    root = _web_root()
    if root is None or not _SIGNAL_OK:
        return False
    try:
        write_open_signal(root, _ARMED_URL, _CLICK_SEQ, _CLICK_URL, _CLICK_STAMP)
    except OSError:
        _SIGNAL_OK = False
        _LOG.warning(
            "Could not publish the pull request for the Selkies page",
            exc_info=True,
        )
        return False
    return True


def _install_open_hook() -> None:
    """Add the opener to the Selkies page once, then publish an empty signal."""
    global _HOOK_READY, _HOOK_FRESH
    if _HOOK_READY:
        return
    root = _web_root()
    if root is None:
        return
    try:
        state = install_open_hook(root)
    except OSError:
        _LOG.warning("Could not install the pull-request opener", exc_info=True)
        return
    if state == "missing":
        return
    _HOOK_READY = True
    _HOOK_FRESH = state == "added"
    if not _publish_signal():
        _HOOK_READY = False
        return
    if _HOOK_FRESH:
        _LOG.info(
            "Refresh the SamDesk page so a finished ticket can open its pull request"
        )


def _set_armed_pull(owner: str, url: str) -> None:
    """Remember the finished pull under the pointer. Another board's arm stays."""
    global _ARMED_URL, _ARMED_BY
    target = _browser_url(url) if url else ""
    if _ARMED_BY == owner and _ARMED_URL == target:
        return
    if not target and _ARMED_BY != owner:
        return
    _ARMED_BY = owner if target else ""
    _ARMED_URL = target
    if _HOOK_READY:
        _publish_signal()


def _publish_click(url: str) -> bool:
    """Record this press so the page can open it if the hover has not arrived."""
    global _CLICK_SEQ, _CLICK_URL, _CLICK_STAMP
    _CLICK_SEQ += 1
    _CLICK_URL = url
    _CLICK_STAMP = time.time_ns() // 1_000_000
    return _publish_signal()


def _launch_browser(url: str) -> None:
    """Open ``url`` in the browser that is showing the canvas.

    That browser is the Selkies page. A process with no page falls back to
    the system browser, off the frame thread: ``webbrowser.open`` waits for
    the helper, and a slow browser must not stall the canvas.
    """
    target = _browser_url(url)
    if not target:
        return
    if not _HOOK_READY:
        _install_open_hook()
    if _HOOK_READY and _publish_click(target):
        return
    threading.Thread(
        target=_open_browser_now,
        args=(target,),
        name="samdesk-open-pr",
        daemon=True,
    ).start()


def _open_browser_now(url: str) -> None:
    try:
        opened = bool(webbrowser.open(url, new=2, autoraise=True))
    except Exception:
        _LOG.warning("Could not open pull request", exc_info=True)
        return
    if not opened:
        _LOG.warning("No browser available to open the pull request")


def _clamp_depth(value: object) -> int:
    try:
        depth = int(value)
    except (TypeError, ValueError):
        return DEFAULT_DEPTH
    return max(1, min(MAX_DEPTH_LIMIT, depth))


def _tooltip(parent: str, text: str, *, text_tag: str = "") -> None:
    """Hover text. ``text_tag`` stays stable so a later poll can replace it."""
    if text_tag and dpg.does_item_exist(text_tag):
        dpg.set_value(text_tag, text)
        return
    tip = f"{parent}::tip"
    if dpg.does_item_exist(tip):
        kids = dpg.get_item_children(tip, 1) or []
        if kids:
            dpg.set_value(kids[0], text)
        return
    if not dpg.does_item_exist(parent):
        return
    with dpg.tooltip(parent=parent, tag=tip):
        if text_tag:
            dpg.add_text(text, wrap=layout.W_XL, tag=text_tag)
        else:
            dpg.add_text(text, wrap=layout.W_XL)


def _lamp_tip(kind: str, status: str) -> str:
    if kind == "complete":
        if status == STATUS_FINISHED:
            return "finished"
        if status in {STATUS_ERROR, STATUS_STARTUP_ERROR}:
            return "failed"
        if status == STATUS_CANCELLED:
            return "cancelled"
        return status or "complete"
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
    pr_url: str = ""


@dataclass
class LiveRow:
    agent_id: str
    order_id: str
    title: str
    status: str


class CursorCloudFactoryFE:
    """Factory board: queued work, running agents, completed orders."""

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        self.redis_url = resolve_redis_url()
        self._root_tag = "primary"
        self._content_parent = ""
        self._frame_registered = False
        self._last_poll = 0.0
        self._has_error = False
        self._link_down = False
        self._fe_failed = False
        self._poll_ran = False
        self._starting = False
        self._redis: Optional[redis.Redis] = None
        self._orders: list[OrderRow] = []
        self._live: list[LiveRow] = []
        self._completed: list[OrderRow] = []
        self._held_completed: list[OrderRow] = []
        # Dismiss hides a ticket for this board only. The settlement hash stays,
        # so a new front-end instance shows the order again.
        self._dismissed: set[str] = set()
        # A mapping, even an empty one, opts into depth. CursorRemoteFactory always
        # passes one so the depth control sits on the remote row.
        self._depth_enabled = parameters is not None
        values = coerce_parameters(parameters)
        self._max_depth = _clamp_depth(values.get(PARAM_MAX_DEPTH) or DEFAULT_DEPTH)
        self._selected_queue = ""
        self._selected_live = ""
        self._selected_complete = ""
        self._col_w = COL_W
        self._title_w = layout.fit_width(
            layout.LAMP, total=layout.well_inner_width(COL_W)
        )
        self._list_h = layout.well_height(DEFAULT_SLOTS)
        self._width = DEFAULT_WIDTH
        self._height = DEFAULT_HEIGHT
        self._zoom = 1.0
        self._layout = layout.LayoutScope()
        self._style_zoom: list[tuple[object, float, float | None]] = []
        self._lamp = layout.LAMP
        self._pad = PAD
        self._ticket_h = layout.ROW_H
        self._abort_h = layout.ROW_H
        self._inner_h = layout.ROW_H
        self.wire = wire
        self._side_lamp = False
        self._top_parent = ""

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def _column_list(self, kind: str) -> str:
        suffix = {
            "queue": "queue_list",
            "live": "live_list",
            "complete": "complete_list",
        }[kind]
        return self._tag(suffix)

    def _shows_complete(self) -> bool:
        """Both factories show queued, running, and complete."""
        return True

    def _px(self, base: float) -> int:
        """Design pixels at the current graph zoom. Never floors above 1."""
        return scaled_size(base, self._zoom)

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
        except (RedisConnectionError, RedisTimeoutError, OSError, RedisError, ValueError) as exc:
            self._redis = None
            self._report_error(f"Redis unavailable: {exc}", exc)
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
        bus = current_graph()
        if bus is not None:
            self._zoom = float(getattr(bus, "zoom", 1.0) or 1.0)
        self._measure(width, height)
        self._ensure_theme()

        # The WHERE sink shares the top control row. An unlabeled pin avoids a
        # spare line that only says "where" between the caption and the board.
        pin = add_where_pin(tag_prefix, role="in", node=self._pin_node(), caption="")
        for spacer in dpg.get_item_children(pin, 1) or ():
            dpg.configure_item(spacer, show=False)
        self._top_parent = pin

        host = parent
        try:
            native = dpg.get_item_type(parent) == "mvAppItemType::mvNode"
        except Exception:
            native = False
        if native:
            host = dpg.add_node_attribute(
                parent=parent,
                attribute_type=dpg.mvNode_Attr_Static,
                tag=self._tag("body"),
            )
        with self._layout:
            with dpg.group(parent=host, tag=self._tag("board")) as board:
                dpg.bind_item_theme(board, layout.node_body_theme())
                self._build_top()
                with layout.row(board, self._tag("columns")):
                    if self._side_lamp:
                        self._build_node_lamp()
                    self._build_column(
                        kind="queue",
                        heading="queued",
                        list_tag="queue_list",
                        button_tag="reject_btn",
                        button_label="remove",
                        button_tip="remove queued order",
                        callback=self._on_remove_queued,
                    )
                    self._build_column(
                        kind="live",
                        heading="running",
                        list_tag="live_list",
                        button_tag="abort_btn",
                        button_label="abort",
                        button_tip="abort cloud agent",
                        callback=self._on_abort_live,
                    )
                    if self._shows_complete():
                        self._build_column(
                            kind="complete",
                            heading="complete",
                            list_tag="complete_list",
                            button_tag="dismiss_btn",
                            button_label="dismiss",
                            button_tip="dismiss completed order",
                            callback=self._on_dismiss_complete,
                        )

        if native and dpg.does_item_exist(self._tag("body")):
            dpg.move_item(pin, parent=tag_prefix, before=self._tag("body"))
        else:
            siblings = dpg.get_item_children(tag_prefix, slot=1) or []
            if siblings and siblings[0] != pin:
                dpg.move_item(pin, parent=tag_prefix, before=siblings[0])
        dpg.set_item_user_data(parent, self._attach())
        self._apply_depth()
        self._poll(force=True)
        _install_open_hook()
        if not self._frame_registered:
            frame_pump.register(self._on_frame)
            self._frame_registered = True
        _LIVE[tag_prefix] = self

    def _pin_node(self) -> str:
        return "CursorCloudFactory"

    def _report_error(self, message: str, exc: BaseException | None = None) -> None:
        """Paint stays as it is. The canvas log gets the failure too."""
        self._fe_failed = True
        log_fe_error(self._pin_node(), message, exc, instance=self._root_tag)

    def _lamp_caption(self) -> str:
        return "factory"

    def _top_reserve(self) -> int:
        return 0

    def _build_top(self) -> None:
        if not self._depth_enabled:
            return
        parent = self._top_parent
        if not parent or not dpg.does_item_exist(parent):
            parent = self._tag("board")
        if not dpg.does_item_exist(parent):
            parent = self._content_parent
        layout.list_row(
            parent,
            self._tag("depth_row"),
            [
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
                ),
            ],
            scope=self._layout,
        )
        if dpg.does_item_exist(self._tag("depth_row")):
            dpg.bind_item_theme(self._tag("depth_row"), layout.node_body_theme())

    def _build_node_lamp(self) -> None:
        layout.lamp(
            dpg.last_container(),
            self._tag("error_lamp_dl"),
            self._tag("error_lamp"),
            COLOR_DIM,
            tooltip=self._lamp_caption(),
            scope=self._layout,
        )

    def _build_column(
        self,
        *,
        kind: str,
        heading: str,
        list_tag: str,
        button_tag: str,
        button_label: str,
        button_tip: str,
        callback,
    ) -> None:
        col = self._tag(f"{kind}_col")
        with dpg.group(tag=col):
            dpg.add_text(heading, color=COLOR_DIM, tag=self._tag(f"{kind}_heading"))
            _tooltip(
                self._tag(f"{kind}_heading"),
                heading,
                text_tag=self._tag(f"{kind}_heading_tip"),
            )
            well = layout.list_well(
                col,
                self._tag(list_tag),
                self._shown_slots(),
                width=COL_W,
                scope=self._layout,
            )
            dpg.bind_item_theme(well, layout.node_body_theme())
            _tooltip(
                self._tag(list_tag),
                heading,
                text_tag=self._tag(f"{kind}_list_tip"),
            )
            layout.button(
                col,
                self._tag(button_tag),
                button_label,
                COL_W,
                tooltip=button_tip,
                callback=callback,
                scope=self._layout,
            )

    def _ensure_theme(self) -> None:
        """Color-only themes. Spacing comes from ``node_body_theme``."""
        theme = self._tag("board_theme")
        if not dpg.does_item_exist(theme):
            with dpg.theme(tag=theme):
                with dpg.theme_component(dpg.mvButton):
                    dpg.add_theme_color(dpg.mvThemeCol_Button, BUTTON)
                    dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (44, 62, 84, 255))
                    dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (20, 140, 160, 255))
                    dpg.add_theme_color(dpg.mvThemeCol_Text, PAPER)
                with dpg.theme_component(dpg.mvChildWindow):
                    dpg.add_theme_color(dpg.mvThemeCol_ChildBg, NODE_BG)
                    dpg.add_theme_color(dpg.mvThemeCol_Border, FRAME)
        row_theme = self._tag("row_theme")
        if not dpg.does_item_exist(row_theme):
            with dpg.theme(tag=row_theme):
                with dpg.theme_component(dpg.mvButton):
                    dpg.add_theme_style(dpg.mvStyleVar_ButtonTextAlign, 0.0, 0.5)
                with dpg.theme_component(dpg.mvButton, enabled_state=False):
                    dpg.add_theme_style(dpg.mvStyleVar_ButtonTextAlign, 0.0, 0.5)
                    dpg.add_theme_color(dpg.mvThemeCol_Text, MUTED)
                    dpg.add_theme_color(dpg.mvThemeCol_Button, FRAME)
                    dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, FRAME)
                    dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, FRAME)
        selected = self._tag("ticket_selected")
        if dpg.does_item_exist(selected):
            return
        with dpg.theme(tag=selected):
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_style(dpg.mvStyleVar_ButtonTextAlign, 0.0, 0.5)
                dpg.add_theme_color(dpg.mvThemeCol_Button, (28, 48, 72, 255))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (36, 70, 96, 255))
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (20, 140, 160, 255))
                dpg.add_theme_color(dpg.mvThemeCol_Text, PAPER)

    def _measure(self, width: int, height: int) -> None:
        """Remember the host box for subclasses. Columns stay on width tokens."""
        self._width = max(int(width), 1)
        self._height = max(int(height), 1)
        self._lamp = self._px(layout.LAMP)
        self._pad = self._px(PAD)
        self._ticket_h = layout.fitted_row_height(self._zoom)
        self._abort_h = self._ticket_h
        self._inner_h = self._ticket_h
        self._col_w = scaled_size(COL_W, self._zoom)
        self._title_w = layout.fitted_flex_width((layout.LAMP,), COL_W, self._zoom)
        self._list_h = layout.fitted_well_height(DEFAULT_SLOTS, self._zoom)

    def _apply_sizes(self) -> None:
        self._size_node_lamp()

    def _size_node_lamp(self) -> None:
        drawlist = self._tag("error_lamp_dl")
        lamp = self._tag("error_lamp")
        box_w = scaled_size(layout.LAMP, self._zoom)
        box_h = layout.fitted_row_height(self._zoom)
        if dpg.does_item_exist(drawlist):
            dpg.configure_item(drawlist, width=box_w, height=box_h)
        if dpg.does_item_exist(lamp):
            dpg.configure_item(
                lamp,
                center=(box_w / 2.0, box_h / 2.0),
                radius=max(1.0, layout.LAMP_RADIUS * self._zoom),
            )

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def _apply_zoom(self, zoom: float) -> None:
        self._zoom = float(zoom)
        content = self._content_parent
        if content and dpg.does_item_exist(content):
            try:
                native = dpg.get_item_type(content) == "mvAppItemType::mvNode"
            except Exception:
                native = False
            if not native:
                cfg = dpg.get_item_configuration(content)
                self._measure(
                    int(cfg.get("width") or self._width),
                    int(cfg.get("height") or self._height),
                )
        self._layout.apply_zoom(self._zoom)
        self._apply_style_zoom()
        self._apply_sizes()
        self._apply_depth()
        self._sync_empty("queue", bool(self._orders))
        self._sync_empty("live", bool(self._live))
        self._sync_empty("complete", bool(self._completed))
        self._paint_tickets()

    def _attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            bus.attach(
                key,
                apply_zoom=self._apply_zoom,
                zoomable=self.zoomable_items(),
            )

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
        self._sync_open_arm()
        if self._starting or self._live:
            self._paint_lamps()
        if self._poll_ran and not self._fe_failed:
            clear_fe_error(self._pin_node(), instance=self._root_tag)

    def shutdown(self) -> None:
        _set_armed_pull(self._root_tag, "")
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

    def list_completed_orders(self) -> list[dict[str, str]]:
        return [
            {"order_id": row.order_id, "title": row.title, "status": row.status}
            for row in self._completed
        ]

    def dismiss_completed_order(self, order_id: str) -> bool:
        """Drop one completed ticket. The settlement record stays put."""
        order_id = str(order_id or "").strip()
        if not order_id or all(row.order_id != order_id for row in self._completed):
            return False
        self._dismissed.add(order_id)
        self._completed = [row for row in self._completed if row.order_id != order_id]
        self._refresh_widgets()
        return True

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
        return self._cancel(row.order_id, agent_id, self.wire.STATUS_ERROR)

    def _cancel(self, order_id: str, agent_id: str = "", status: str = "") -> bool:
        if not self._connect_redis():
            self._link_down = True
            self._paint_lamps()
            return False
        client = self._redis
        assert client is not None
        try:
            self.wire.publish_finished(
                client,
                self.wire.cloudfinished_fields(
                    order_id=order_id,
                    status=status or self.wire.STATUS_CANCELLED,
                    agent_id=agent_id,
                ),
            )
        except RedisError as exc:
            self._redis = None
            self._has_error = True
            self._link_down = True
            self._paint_lamps()
            self._report_error(f"Redis publish failed: {exc}", exc)
            return False
        self._poll(force=True)
        return True

    def _shown_slots(self) -> int:
        """Rows each well reserves. MAX_DEPTH is claimed up front, then they scroll.

        The running and complete columns use the same height so the buttons
        stay aligned. Orders arriving or leaving do not resize the node.
        """
        if not self._depth_enabled:
            return DEFAULT_SLOTS
        return self._max_depth

    def _apply_depth(self) -> None:
        if not self._depth_enabled:
            return
        slots = self._shown_slots()
        # apply_zoom refits the recorded row count. A depth change has to
        # update that count or the wells snap back.
        self._remember_well_rows(slots)
        height = layout.fitted_well_height(slots, self._zoom)
        for suffix in ("queue_list", "live_list", "complete_list"):
            tag = self._tag(suffix)
            if dpg.does_item_exist(tag):
                dpg.configure_item(tag, height=height)

    def _remember_well_rows(self, slots: int) -> None:
        targets = {
            self._tag("queue_list"),
            self._tag("live_list"),
            self._tag("complete_list"),
        }
        self._layout._wells = [
            (tag, outer, slots if tag in targets else rows, row_h)
            for tag, outer, rows, row_h in self._layout._wells
        ]

    def _on_depth_changed(self, sender, app_data, user_data=None) -> None:
        _ = user_data
        depth = _clamp_depth(
            app_data if app_data is not None else dpg.get_value(sender)
        )
        self._max_depth = depth
        if dpg.does_item_exist(sender):
            dpg.set_value(sender, depth)
        self._apply_depth()
        self._sync_empty("queue", bool(self._orders))
        self._sync_empty("live", bool(self._live))
        self._sync_empty("complete", bool(self._completed))

    def _on_remove_queued(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.remove_queued_order(self._selected_queue)

    def _on_abort_live(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.abort_cloud_agent(self._selected_live)

    def _on_dismiss_complete(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.dismiss_completed_order(self._selected_complete)

    def _on_ticket_pressed(self, sender, app_data=None, user_data=None) -> None:
        _ = sender, app_data
        if not isinstance(user_data, tuple) or len(user_data) != 2:
            return
        kind, key = user_data
        if kind == "queue":
            self._selected_queue = str(key)
        elif kind == "live":
            self._selected_live = str(key)
        elif kind == "complete":
            self._selected_complete = str(key)
            self._open_completed_pull(str(key))
        self._paint_selection()

    def _completed_pull(self, order_id: str) -> str:
        """Browser URL for a finished order, else empty.

        Failed and cancelled rows never open, even when a URL was stored.
        """
        row = next((item for item in self._completed if item.order_id == order_id), None)
        if row is None or row.status != self.wire.STATUS_FINISHED:
            return ""
        return _browser_url(row.pr_url)

    def _open_completed_pull(self, order_id: str) -> None:
        url = self._completed_pull(order_id)
        if url:
            _open_pull_request(url)
            return
        # The page may already have opened the pull under the pointer. A press
        # that is not a successful run tells it to close that tab.
        if _HOOK_READY:
            _publish_click("")

    def _sync_open_arm(self) -> None:
        """Publish the finished pull under the pointer, before the press."""
        if not _HOOK_READY:
            return
        url = ""
        for row in self._completed:
            btn = self._tag(f"complete_title_{row.order_id}")
            if not dpg.does_item_exist(btn):
                continue
            try:
                hovered = bool(dpg.is_item_hovered(btn))
            except Exception:
                continue
            if not hovered:
                continue
            url = self._completed_pull(row.order_id)
            break
        _set_armed_pull(self._root_tag, url)

    def _scan_runs(self, client: redis.Redis) -> dict[str, dict[str, str]]:
        runs: dict[str, dict[str, str]] = {}
        for key in client.scan_iter(
            match=f"{self.wire.CLOUDRUN_PREFIX}*", count=HASH_SCAN_COUNT
        ):
            try:
                agent_id = self.wire.agent_id_from_key(key)
                parsed = self.wire.parse_cloudrun(client.hgetall(key))
            except ValueError:
                continue
            runs[agent_id] = parsed
        return runs

    def _remembered_outcome(self, client: redis.Redis, order_id: str) -> dict[str, str]:
        """``CLOUDSETTLED`` for this order, or empty when it has not finished."""
        if not order_id:
            return {}
        try:
            raw = client.hgetall(self.wire.cloudsettled_key(order_id))
        except RedisError:
            return {}
        if not raw:
            return {}
        try:
            return self.wire.parse_cloudfinished(raw)
        except ValueError:
            return {}

    def _finished_by_order(self, client: redis.Redis) -> dict[str, dict[str, str]]:
        entries = client.xrevrange(self.wire.CLOUDFINISHED_STREAM, count=FINISHED_RECENT)
        by_order: dict[str, dict[str, str]] = {}
        for _entry_id, fields in entries:
            try:
                parsed = self.wire.parse_cloudfinished(fields)
            except ValueError:
                continue
            by_order.setdefault(parsed["order_id"], parsed)
        return by_order

    def _split_orders(
        self,
        client: redis.Redis,
        live_by_order: dict[str, dict[str, str]],
        finished_by_order: dict[str, dict[str, str]],
        handed_off: Mapping[str, str],
    ) -> tuple[list[OrderRow], list[OrderRow]]:
        """Waiting orders, and orders that finished, failed, or were cancelled.

        A pull URL or a terminal status means the order is done and lands
        on the complete column. A successful row keeps its pull URL so a
        press can open it.
        """
        sink_id = member_id_from_node(self._root_tag)
        hashes = work_wire.list_work(client, sink_id=sink_id)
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
        queued: list[OrderRow] = []
        completed: list[OrderRow] = []
        failures = {
            self.wire.STATUS_ERROR,
            self.wire.STATUS_CANCELLED,
            self.wire.STATUS_STARTUP_ERROR,
        }
        for fields in hashes:
            try:
                parsed = work_wire.cloud_order_from_work(fields)
            except ValueError:
                queued.append(
                    OrderRow(
                        order_id=str(fields.get("order_id") or ""),
                        title="untitled",
                        status="",
                    )
                )
                continue
            order_id = parsed["order_id"]
            if live_by_order.get(order_id):
                continue
            # The stream window is short and shared. The hash is the outcome
            # that remains after that window, including a handoff (PR URL,
            # no stream entry).
            done = self._remembered_outcome(client, order_id) or (
                finished_by_order.get(order_id) or {}
            )
            status = str(done.get("status") or "")
            pr_url = str(done.get("pr_url") or "") or str(handed_off.get(order_id) or "")
            success = order_id in handed_off or (bool(pr_url) and status not in failures)
            if success and status not in TERMINAL_STATUSES:
                status = self.wire.STATUS_FINISHED
            row = OrderRow(
                order_id=order_id,
                title=parsed["title"],
                status=status,
                pr_url=pr_url if success else "",
            )
            if (status in TERMINAL_STATUSES or success) and self._shows_complete():
                completed.append(row)
                continue
            if success:
                continue
            queued.append(row)
        return queued, completed

    def _queued_from_work(
        self,
        client: redis.Redis,
        live_by_order: dict[str, dict[str, str]],
        finished_by_order: dict[str, dict[str, str]],
        handed_off: Mapping[str, str],
    ) -> list[OrderRow]:
        queued, completed = self._split_orders(
            client, live_by_order, finished_by_order, handed_off
        )
        self._held_completed = completed
        return queued

    def _apply_completed(self) -> None:
        if not self._shows_complete():
            self._completed = []
            return
        self._completed = [
            row for row in self._held_completed if row.order_id not in self._dismissed
        ]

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
            self._poll_ran = False
            return
        self._poll_ran = True
        self._fe_failed = False
        self._last_poll = now

        if not self._connect_redis():
            self._orders = []
            self._live = []
            self._completed = []
            self._held_completed = []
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
                run["order_id"]: str(run["pr_url"] or "")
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
            self._apply_completed()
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
        except RedisError as exc:
            self._redis = None
            self._has_error = True
            self._link_down = True
            self._starting = any(not row.status for row in self._orders)
            self._report_error(f"Redis read failed: {exc}", exc)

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
            return STATUS_PENDING if on else STATUS_OFF
        phase = (time.monotonic() / LAMP_PULSE_SEC) % 1.0
        t = 0.35 + 0.65 * abs(1.0 - 2.0 * phase)
        return mix_rgba(STATUS_OFF, STATUS_PENDING, t)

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
        for kind, label in (
            ("queue", "queued"),
            ("live", "running"),
            ("complete", "complete"),
        ):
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
        for row in self._completed:
            self._paint_lamp(
                self._tag(f"complete_lamp_{row.order_id}"),
                self._ticket_lamp_color(row.status, live=False),
                row.status,
            )

    def _refresh_widgets(self) -> None:
        self._apply_depth()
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
        self._sync_column(
            "complete",
            [row.order_id for row in self._completed],
            [(row.order_id, row.title, row.status) for row in self._completed],
        )
        if self._selected_queue not in {row.order_id for row in self._orders}:
            self._selected_queue = self._orders[0].order_id if self._orders else ""
        if self._selected_live not in {row.agent_id for row in self._live}:
            self._selected_live = self._live[0].agent_id if self._live else ""
        if self._selected_complete not in {row.order_id for row in self._completed}:
            self._selected_complete = (
                self._completed[0].order_id if self._completed else ""
            )
        self._paint_tickets()
        self._paint_selection()
        self._paint_lamps()

    def _sync_column(
        self, kind: str, keys: list[str], rows: list[tuple[str, str, str]]
    ) -> None:
        parent = self._column_list(kind)
        if not dpg.does_item_exist(parent):
            return
        wanted = set(keys)
        children = list(dpg.get_item_children(parent, slot=1) or [])
        prefix = f"{self._root_tag}::{kind}_row_"
        for child in children:
            alias = str(dpg.get_item_alias(child) or "")
            if not alias.startswith(prefix):
                continue
            key = alias[len(prefix) :]
            if key not in wanted:
                dpg.delete_item(child)
        for key, title, status in rows:
            self._ensure_ticket(kind, key, title, status)
        self._sync_empty(kind, bool(keys))

    def _well_inner(self) -> tuple[int, int]:
        pad_x = int(snap_style(layout.FRAME_PADDING[0] * self._zoom, layout.FRAME_PADDING[0]))
        pad_y = int(snap_style(layout.FRAME_PADDING[1] * self._zoom, layout.FRAME_PADDING[1]))
        return (
            max(1, scaled_size(COL_W, self._zoom) - 2 * pad_x),
            max(1, layout.fitted_well_height(self._shown_slots(), self._zoom) - 2 * pad_y),
        )

    def _sync_empty(self, kind: str, occupied: bool) -> None:
        """Fill an empty well. Child windows publish no screen rect, so the
        gap between the heading and the abort button would read as unused space.
        """
        tag = self._tag(f"{kind}_empty")
        if occupied:
            if dpg.does_item_exist(tag):
                dpg.delete_item(tag)
            return
        well = self._column_list(kind)
        if not dpg.does_item_exist(well):
            return
        width, height = self._well_inner()
        if dpg.does_item_exist(tag):
            dpg.configure_item(tag, width=width, height=height)
            return
        dpg.add_drawlist(parent=well, tag=tag, width=width, height=height)

    def _title_tip(self, kind: str, title: str, status: str, pull: str = "") -> str:
        name = (title or "").strip() or "untitled"
        detail = _lamp_tip(kind, status)
        if pull:
            action = "open pull request"
            if _HOOK_FRESH:
                action = "refresh the page · open pull request"
            detail = f"{detail} · {action}"
        return f"{name}\n{detail}"

    def _row_tip(self, kind: str, key: str, title: str, status: str) -> str:
        pull = self._completed_pull(key) if kind == "complete" else ""
        return self._title_tip(kind, title, status, pull)

    def _fit(self, text: str, item: str, width: float) -> str:
        """``text`` shortened with an ellipsis so it fits ``width`` px."""
        font = 0
        cur = item
        while cur and dpg.does_item_exist(cur):
            try:
                bound = dpg.get_item_font(cur)
            except Exception:
                bound = 0
            if bound:
                font = bound
                break
            cur = dpg.get_item_parent(cur)

        def measure(value: str) -> float:
            size = dpg.get_text_size(value, font=font) if font else dpg.get_text_size(value)
            if not size or size[0] <= 0:
                return len(value) * 9.0 * self._zoom
            return float(size[0])

        if measure(text) <= width:
            return text
        cut = text
        while cut and measure(cut + ELLIPSIS) > width:
            cut = cut[:-1]
        return (cut + ELLIPSIS) if cut else ELLIPSIS

    def _label_ticket(self, kind: str, key: str, title: str) -> None:
        btn = self._tag(f"{kind}_title_{key}")
        if not dpg.does_item_exist(btn):
            return
        name = (title or "").strip() or "untitled"
        cfg = dpg.get_item_configuration(btn)
        # Configured width tracks zoom immediately. The screen rect lags a frame
        # and would clip a title that still fits.
        width = float(cfg.get("width") or self._title_w)
        pad = 2 * layout.FRAME_PADDING[0] * self._zoom + 4
        dpg.configure_item(btn, label=self._fit(name, btn, max(8.0, width - pad)))
        dpg.set_item_user_data(btn, (kind, key))

    def _ensure_ticket(self, kind: str, key: str, title: str, status: str) -> None:
        parent = self._column_list(kind)
        row_tag = self._tag(f"{kind}_row_{key}")
        title_tag = self._tag(f"{kind}_title_{key}")
        lamp_dl = self._tag(f"{kind}_lamp_dl_{key}")
        tip = _lamp_tip(kind, status)
        tip_tag = self._tag(f"{kind}_lamp_tip_{key}")
        title_tip = self._tag(f"{kind}_title_tip_{key}")
        if dpg.does_item_exist(row_tag):
            self._label_ticket(kind, key, title)
            _tooltip(title_tag, self._row_tip(kind, key, title, status), text_tag=title_tip)
            _tooltip(f"{lamp_dl}::hover", tip, text_tag=tip_tag)
            self._sync_empty(kind, True)
            return
        if not dpg.does_item_exist(parent):
            return
        layout.list_row(
            parent,
            row_tag,
            [
                (
                    "lamp",
                    layout.LAMP,
                    lamp_dl,
                    {
                        "dot": self._tag(f"{kind}_lamp_{key}"),
                        "color": COLOR_DIM,
                        "tooltip": "blue: live · green: ok · red: failed · grey: idle",
                    },
                ),
                (
                    "button",
                    layout.FLEX,
                    title_tag,
                    {
                        "label": "",
                        "callback": self._on_ticket_pressed,
                        "user_data": (kind, key),
                        "tooltip": self._row_tip(kind, key, title, status),
                    },
                ),
            ],
            scope=self._layout,
        )
        dpg.bind_item_theme(title_tag, self._tag("row_theme"))
        if self._zoom != 1.0:
            # Scales the new row. That same pass fits every recorded well,
            # so the depth height has to be put back afterwards.
            self._layout.apply_zoom(self._zoom)
            self._apply_depth()
        self._label_ticket(kind, key, title)
        _tooltip(title_tag, self._row_tip(kind, key, title, status), text_tag=title_tip)
        _tooltip(f"{lamp_dl}::hover", tip, text_tag=tip_tag)
        self._sync_empty(kind, True)

    def _paint_tickets(self) -> None:
        for row in self._orders:
            self._label_ticket("queue", row.order_id, row.title)
            _tooltip(
                self._tag(f"queue_title_{row.order_id}"),
                self._title_tip("queue", row.title, row.status),
                text_tag=self._tag(f"queue_title_tip_{row.order_id}"),
            )
        for row in self._live:
            self._label_ticket("live", row.agent_id, row.title)
            _tooltip(
                self._tag(f"live_title_{row.agent_id}"),
                self._title_tip("live", row.title, row.status),
                text_tag=self._tag(f"live_title_tip_{row.agent_id}"),
            )
        for row in self._completed:
            self._label_ticket("complete", row.order_id, row.title)
            _tooltip(
                self._tag(f"complete_title_{row.order_id}"),
                self._row_tip("complete", row.order_id, row.title, row.status),
                text_tag=self._tag(f"complete_title_tip_{row.order_id}"),
            )

    def _paint_selection(self) -> None:
        selected = self._tag("ticket_selected")
        idle = self._tag("row_theme")
        for row in self._orders:
            tag = self._tag(f"queue_title_{row.order_id}")
            if dpg.does_item_exist(tag):
                dpg.bind_item_theme(
                    tag, selected if row.order_id == self._selected_queue else idle
                )
        for row in self._live:
            tag = self._tag(f"live_title_{row.agent_id}")
            if dpg.does_item_exist(tag):
                dpg.bind_item_theme(
                    tag, selected if row.agent_id == self._selected_live else idle
                )
        for row in self._completed:
            tag = self._tag(f"complete_title_{row.order_id}")
            if dpg.does_item_exist(tag):
                dpg.bind_item_theme(
                    tag, selected if row.order_id == self._selected_complete else idle
                )


def _fe(tag_prefix: str) -> Optional[CursorCloudFactoryFE]:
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
    """ABORT_CLOUD_AGENT — file an agent_id from LIST_RUNNING_CLOUD_AGENTS as failed."""
    fe = _fe(tag_prefix)
    return False if fe is None else fe.abort_cloud_agent(agent_id)


def remove_queued_order(tag_prefix: str, order_id: str) -> bool:
    """REMOVE_QUEUED_ORDER — refuse an order_id from LIST_QUEUED_ORDERS."""
    fe = _fe(tag_prefix)
    return False if fe is None else fe.remove_queued_order(order_id)


def list_completed_orders(tag_prefix: str) -> list[dict[str, str]]:
    """LIST_COMPLETED_ORDERS — orders that finished, failed, or were cancelled."""
    fe = _fe(tag_prefix)
    return [] if fe is None else fe.list_completed_orders()


def dismiss_completed_order(tag_prefix: str, order_id: str) -> bool:
    """DISMISS_COMPLETED_ORDER — remove an order_id from LIST_COMPLETED_ORDERS."""
    fe = _fe(tag_prefix)
    return False if fe is None else fe.dismiss_completed_order(order_id)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    """Module-level builder for FeSpec / SamDesk canvas hosting."""
    CursorCloudFactoryFE({} if parameters is None else parameters).build_ui(
        parent, tag_prefix=tag_prefix, width=width, height=height
    )


def bind_build(parameters: Optional[Mapping[str, str]] = None):
    """FeSpec ``build`` closed over the parameters a graph saved for this member.

    Defined here so the wrapper's module is this app, which is where
    ``preview_fixtures`` lives.
    """
    values = {} if parameters is None else parameters

    def build(parent: str, **kwargs: object) -> None:
        build_ui(parent, parameters=values, **kwargs)

    return build


def read_parameters(tag_prefix: str) -> dict[str, str]:
    """Current MAX_DEPTH of the instance hosted under ``tag_prefix``."""
    depth_tag = f"{tag_prefix}::max_depth"
    if not dpg.does_item_exist(depth_tag):
        return {}
    return {PARAM_MAX_DEPTH: str(_clamp_depth(dpg.get_value(depth_tag)))}


def preview_fixtures(state: str):
    """Fake rows for ``scripts/node_preview.py``. ``None``: state does not apply."""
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
        node._link_down = False
        node._has_error = False
        node._poll = lambda force=False: None
        node._selected_queue = node._orders[0].order_id if node._orders else ""
        node._selected_live = node._live[0].agent_id if node._live else ""
        node._selected_complete = (
            node._completed[0].order_id if node._completed else ""
        )
        node._refresh_widgets()

    return {"feed": feed}


def main() -> None:
    raise SystemExit(
        "CursorCloudFactory FE is canvas-only. Drop it from the SamDesk Catalog."
    )


if __name__ == "__main__":
    main()
