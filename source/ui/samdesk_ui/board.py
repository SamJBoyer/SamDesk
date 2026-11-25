"""Shared skeleton for list-board nodes: a REPO input, a WHEN poll jack, a well of rows.

IssueSelector, MergeResolver, and BranchSelector are the same instrument
with different rows: a repo arrives on the REPO cable, a WHEN pulse fetches once
on a worker thread, results come back through a UI queue drained on the frame,
and a ``MAX_DEPTH``-row well holds the rows without resizing the node.

``PollBoard`` owns that skeleton. A subclass supplies the node's own face
(``build_ui``), the fetch (``_fetch_once``), the queue handling
(``_drain_ui_queue``), and its rows (``_label_row``, dispatch). It sets:

* ``NODE`` — node name for ``log_fe_error`` and theme tags.
* ``WELL`` — tag suffix of the row well (``list_well``).
* ``ROW_GROUP`` / ``ROW_BUTTON`` — tag suffix formats of each row's
  ``list_row`` group and its flex button; ``{}`` is the row id.
* ``live`` — the module's ``_LIVE`` map, so shutdown unregisters the instance.

Rows live in ``self._rows`` keyed by id. Every method here runs on the frame
thread except ``_poll_loop`` (the worker).
"""

from __future__ import annotations

import queue
import threading
from typing import Any, ClassVar, Mapping, Optional

import dearpygui.dearpygui as dpg
import redis
from samdesk_contracts import clear_fe_error, coerce_parameters, log_fe_error
from samdesk_contracts.chrome import FRAME, MUTED, STATUS_FAIL
from samdesk_contracts.supervisor_client import redis_connect, resolve_redis_url

from samdesk_ui import layout
from samdesk_ui.cables import cable_field, connected_repo, current_graph
from samdesk_ui.zoom import scaled_size, snap_style

PARAM_MAX_DEPTH = "MAX_DEPTH"
DEFAULT_DEPTH = 2
MAX_DEPTH_LIMIT = 20
ELLIPSIS = "…"


# --- helpers shared by every board ---


def clamp_depth(value: object, default: int = DEFAULT_DEPTH, limit: int = MAX_DEPTH_LIMIT) -> int:
    """``MAX_DEPTH`` as an int in ``1..limit``; ``default`` when it does not parse."""
    try:
        depth = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(limit, depth))


def reserved_pad_height(filled: int, shown: int, zoom: float) -> int:
    """Height of the blank under ``filled`` rows inside a ``shown``-row well.

    Zero when every reserved row is occupied. The theme's gap ahead of the
    blank is not part of this height, so the well does not grow a scrollbar.
    """
    shown = max(1, int(shown))
    filled = max(0, int(filled))
    if filled >= shown:
        return 0
    gap = int(snap_style(layout.ITEM_SPACING[1] * float(zoom), layout.ITEM_SPACING[1]))
    row_h = layout.fitted_row_height(zoom)
    inner = shown * row_h + (shown - 1) * gap
    if filled <= 0:
        return max(1, inner)
    return max(0, inner - filled * row_h - filled * gap)


def row_theme(node: str) -> str:
    """Rows read as a list: labels start at the left, a disarmed row goes quiet."""
    tag = f"{node}::row_theme"
    if dpg.does_item_exist(tag):
        return tag
    with dpg.theme(tag=tag):
        with dpg.theme_component(dpg.mvButton):
            dpg.add_theme_style(dpg.mvStyleVar_ButtonTextAlign, 0.0, 0.5)
        with dpg.theme_component(dpg.mvButton, enabled_state=False):
            dpg.add_theme_style(dpg.mvStyleVar_ButtonTextAlign, 0.0, 0.5)
            dpg.add_theme_color(dpg.mvThemeCol_Text, MUTED)
            dpg.add_theme_color(dpg.mvThemeCol_Button, FRAME)
            dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, FRAME)
            dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, FRAME)
    return tag


def row_id(value: object) -> Optional[int]:
    """A positive row id from LIST_TICKETS (``12``, ``"12"``, ``"#12"``), else ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    text = str(value or "").strip().lstrip("#")
    if text.isdigit() and int(text) > 0:
        return int(text)
    return None


def hide_pin_spacers(pin: str) -> None:
    """Drop the spacer a pin adds, so the pin can share a row with controls."""
    for spacer in dpg.get_item_children(pin, 1) or ():
        dpg.configure_item(spacer, show=False)


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# --- the board ---


class PollBoard:
    NODE: ClassVar[str] = ""
    WELL: ClassVar[str] = "ticket_scroll"
    ROW_GROUP: ClassVar[str] = "ticket_row_{}"
    ROW_BUTTON: ClassVar[str] = "ticket_btn_{}"
    live: ClassVar[dict[str, Any]] = {}

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        self._ui_queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._poll_thread: Optional[threading.Thread] = None
        self._state_lock = threading.Lock()
        self._values = coerce_parameters(parameters)
        # The repo URL comes only from the REPO input, copied in on each frame.
        self._current_repo_url = ""
        self._max_depth = clamp_depth(self._values.get(PARAM_MAX_DEPTH, "") or DEFAULT_DEPTH)
        self._rows: dict[int, Any] = {}
        self._redis: Optional[redis.Redis] = None
        self.redis_url = resolve_redis_url()
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._row_layouts: dict[int, layout.LayoutScope] = {}
        self._zoom = 1.0
        self._connect_redis()

    # --- identity and lifecycle ---

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def _connect_redis(self) -> None:
        try:
            self._redis = redis_connect(self.redis_url)
            self._redis.ping()
        except (redis.RedisError, OSError, ValueError):
            self._redis = None

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def _attach(self):
        """Hook the node into the graph bus. Returns the host's close callback."""
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            self._zoom = float(getattr(bus, "zoom", 1.0) or 1.0)
            bus.attach(
                key,
                evaluate=self._evaluate,
                apply_zoom=self._apply_zoom,
                zoomable=self.zoomable_items(),
            )

        def close() -> None:
            self.shutdown()
            graph = current_graph()
            if graph is not None:
                graph.detach(key)

        return close

    def _evaluate(self, dt: float) -> None:
        _ = dt
        self._on_frame()

    def _on_frame(self) -> None:
        """Per frame: follow the REPO cable, then apply what the worker sent."""
        if not dpg.does_item_exist(self._root_tag):
            return
        self._sync_url_from_connection()
        self._drain_ui_queue()

    def _start_services(self) -> None:
        if self._poll_thread and self._poll_thread.is_alive():
            return
        self._stop.clear()
        self._poll_thread = threading.Thread(
            target=self._poll_loop, name=f"{self.NODE}-poll", daemon=True
        )
        self._poll_thread.start()

    def shutdown(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._poll_thread:
            self._poll_thread.join(timeout=2.0)
            self._poll_thread = None
        client, self._redis = self._redis, None
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
        self.live.pop(self._root_tag, None)

    def _seat_poll_pin(self, pin: str) -> None:
        """Park the WHEN input above the body so it sits under the title bar."""
        node = self._root_tag
        if not dpg.does_item_exist(node):
            return
        children = dpg.get_item_children(node, slot=1) or []
        # Child ids are integers. The caption row used to lead this list; with
        # it gone WHEN is already first, and Dear PyGui rejects moving an
        # attribute before itself.
        if (
            not children
            or not dpg.does_item_exist(pin)
            or children[0] == dpg.get_alias_id(pin)
        ):
            return
        dpg.move_item(pin, parent=node, before=children[0])

    # --- the REPO cable and the poll ---

    def _sync_url_from_connection(self) -> None:
        url = cable_field(connected_repo(self._root_tag), "repo_url")
        with self._state_lock:
            previous = self._current_repo_url
            self._current_repo_url = url
        if previous == url:
            return
        # The first attach only records the URL: cabling git does not fetch,
        # and the board stays idle until a poll. Moving or dropping the cable
        # clears rows that belonged to the previous URL.
        if not previous:
            return
        self._clear_board()

    def _accepts_repo(self, fetched_for: object) -> bool:
        """Poll messages carry the URL they were fetched for. Fixtures omit it."""
        if fetched_for is None:
            return True
        return str(fetched_for) == self._current_repo_url

    def poll_remote(self) -> None:
        """POLL_REMOTE: fetch once from the cabled repo.

        A WHEN cable calls this. The repo URL is copied here, on the frame
        thread, and the fetch runs once on the worker. Nothing polls on a timer.
        """
        self._sync_url_from_connection()
        self._wake.set()

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait()
            if self._stop.is_set():
                return
            self._wake.clear()
            try:
                self._fetch_once()
            except Exception as exc:  # noqa: BLE001 - a later poll must still run
                with self._state_lock:
                    url = self._current_repo_url
                message = f"Poll failed: {exc}"
                log_fe_error(self.NODE, message, exc, instance=self._root_tag)
                self._report_poll_failure(message, exc, url)

    def _report_poll_failure(self, message: str, exc: BaseException, url: str) -> None:
        """Worker thread: queue the failure for the face."""
        self._ui_queue.put(("status", message, STATUS_FAIL, url))

    def _fetch_once(self) -> None:  # pragma: no cover - every board overrides
        raise NotImplementedError

    def _drain_ui_queue(self) -> None:  # pragma: no cover - every board overrides
        raise NotImplementedError

    # --- status ---

    def _set_conn_light(self, color: tuple[int, int, int, int]) -> None:
        tag = self._tag("conn_light")
        if dpg.does_item_exist(tag):
            dpg.configure_item(tag, fill=color, color=color)

    def _set_status(self, text: str, color: tuple[int, int, int, int]) -> None:
        status = self._tag("status_text")
        if dpg.does_item_exist(status):
            dpg.set_value(status, text)
            dpg.configure_item(status, color=color)
        self._set_conn_light(color)
        if color == STATUS_FAIL:
            log_fe_error(self.NODE, text, instance=self._root_tag)
        else:
            clear_fe_error(self.NODE, instance=self._root_tag)

    def _clear_rows(self) -> None:
        for rid in list(self._rows):
            self._drop_row(rid)
        self._apply_layout()

    def _clear_board(self) -> None:
        self._clear_rows()
        if self._current_repo_url:
            self._set_status("Idle", MUTED)
        else:
            self._set_status("No Git connection", MUTED)

    def _drop_row(self, rid: int) -> None:
        tag = self._tag(self.ROW_GROUP.format(rid))
        if dpg.does_item_exist(tag):
            dpg.delete_item(tag)
        self._rows.pop(rid, None)
        scope = self._row_layouts.pop(rid, None)
        if scope is not None:
            scope.release()

    # --- tooltips ---

    def _add_tip(self, tag: str, text: str) -> None:
        if dpg.does_item_exist(f"{tag}::tip"):
            return
        with dpg.tooltip(parent=tag, tag=f"{tag}::tip"):
            dpg.add_text(text, wrap=layout.W_XL, tag=f"{tag}::tip_text")

    def _set_tip(self, tag: str, text: str) -> None:
        tip_text = f"{tag}::tip_text"
        if dpg.does_item_exist(tip_text):
            dpg.set_value(tip_text, text)
            return
        if dpg.does_item_exist(tag):
            self._add_tip(tag, text)

    # --- the well and zoom ---

    def _visible_rows(self) -> int:
        """Rows the well reserves. MAX_DEPTH is claimed up front.

        More rows than that still seat, and the list scrolls. Nothing is
        dropped, and fewer rows do not shrink the node.
        """
        return self._max_depth

    def _on_depth_changed(self, sender, app_data, user_data=None) -> None:
        _ = user_data
        depth = clamp_depth(app_data if app_data is not None else dpg.get_value(sender))
        self._max_depth = depth
        if dpg.does_item_exist(sender):
            dpg.set_value(sender, depth)
        self._apply_layout()

    def _apply_layout(self) -> None:
        scroll = self._tag(self.WELL)
        if dpg.does_item_exist(scroll):
            # The well is not on ``self._layout``. Its height is MAX_DEPTH,
            # which changes only when the depth field does.
            dpg.configure_item(
                scroll,
                width=scaled_size(layout.W_XL, self._zoom),
                height=layout.fitted_well_height(self._visible_rows(), self._zoom),
                show=True,
            )
        self._hold_depth()

    def _hold_depth(self) -> None:
        """Fill the rows MAX_DEPTH reserved that no row is using.

        A child window publishes no screen rect, so the unused part of the
        well would not hold the node open. The filler sits under the rows.
        """
        scroll = self._tag(self.WELL)
        pad = self._tag("depth_pad")
        if not dpg.does_item_exist(scroll):
            return
        height = reserved_pad_height(len(self._rows), self._visible_rows(), self._zoom)
        if height <= 0:
            if dpg.does_item_exist(pad):
                dpg.delete_item(pad)
            return
        pad_x = int(snap_style(layout.FRAME_PADDING[0] * self._zoom, layout.FRAME_PADDING[0]))
        width = max(1, scaled_size(layout.W_XL, self._zoom) - 2 * pad_x)
        if dpg.does_item_exist(pad):
            dpg.configure_item(pad, width=width, height=height)
            dpg.move_item(pad, parent=scroll)
            return
        dpg.add_drawlist(parent=scroll, tag=pad, width=width, height=height)

    def _fit_row_widths(self) -> None:
        """Match each row to the well's inner width after pixel snapping.

        Scaling the lamp and the label independently is a pixel wider than the
        padded well at some wheel steps (0.909), which scrolls the row sideways.
        """
        flex = layout.fitted_flex_width((layout.LAMP,), layout.W_XL, self._zoom)
        for rid in self._rows:
            btn = self._tag(self.ROW_BUTTON.format(rid))
            if dpg.does_item_exist(btn):
                dpg.configure_item(btn, width=flex)

    def _apply_zoom(self, zoom: float) -> None:
        self._zoom = float(zoom)
        self._layout.apply_zoom(self._zoom)
        for scope in self._row_layouts.values():
            scope.apply_zoom(self._zoom)
        self._fit_row_widths()
        self._apply_layout()
        for row in self._rows.values():
            self._label_row(row)

    def _label_row(self, row: Any) -> None:  # pragma: no cover - every board overrides
        raise NotImplementedError

    def _fit(self, text: str, item: str, width: float) -> str:
        """``text`` shortened with an ellipsis so it fits ``width`` px in ``item``'s font."""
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
        return cut + ELLIPSIS
