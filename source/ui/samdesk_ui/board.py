"""Shared view skeleton for list-board nodes: a REPO input, a WHEN poll jack, a well of rows.

IssueSelector, MergeResolver, and BranchSelector are the same instrument with
different rows. Since the graph runners split (#492, wave 3 #500) the logic is
the board's model, a ``samdesk_contracts.runner.board.BoardModel`` subclass
beside each node's entry module: the REPO cable, the one-shot poll on a worker,
claims, modes, filters, rows, status text, and WHEN outputs. ``PollBoard`` is
the Dear PyGui half, a ``samdesk_ui.hosted_model.ModelView``: it draws the
model's ``state()`` and turns clicks into action requests.

A subclass supplies the node's face (``build_ui``), its rows
(``_add_row`` / ``_update_row`` / ``_label_row``), and ``_render_board(state)``.
It sets:

* ``NODE`` — node name for theme tags.
* ``WELL`` — tag suffix of the row well (``list_well``).
* ``ROW_GROUP`` / ``ROW_BUTTON`` — tag suffix formats of each row's
  ``list_row`` group and its flex button; ``{}`` is the row key.
* ``live`` — the module's ``_LIVE`` map, so shutdown unregisters the instance.
* ``model_class`` — the board's model.
* ``MODEL_FIELDS`` / ``MODEL_METHODS`` — older names tests and tools reach
  into (``node._rows``, ``node._fetch_labeled``). Each becomes a property or a
  method that reads or pokes the model (never a copy of its state).

Double hosting (runner.md, "Boards"): while the member's graph is in
``RUNNER:GRAPHS`` a graph runner runs the same model headless. The canvas copy
is then passive: it is checked on a worker every few seconds and right before
every press, and a passive model neither polls, claims, dispatches, nor fires
WHEN.

Compatibility: ``_ui_queue`` / ``_drain_ui_queue``, ``_wake`` / ``_stop`` /
``_poll_loop`` / ``_fetch_once`` are the old worker-thread seams. The canvas
no longer runs that thread; previews and older tests still feed the queue,
and ``frame`` drains it into the model.
"""

from __future__ import annotations

import queue
import sys
import threading
import time
from typing import Any, Callable, ClassVar, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import coerce_parameters, offload
from samdesk_contracts.chrome import (
    FRAME,
    MUTED,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
    STATUS_WARN,
    connecting_lamp,
)
from samdesk_contracts.node_logging import log_fe_error
from samdesk_contracts.runner.board import (  # noqa: F401 - re-exported for the boards
    DEFAULT_DEPTH,
    MAX_DEPTH_LIMIT,
    PARAM_MAX_DEPTH,
    PASSIVE_NOTE,
    SET_MAX_DEPTH,
    clamp_depth,
    plural,
    row_id,
)
from samdesk_contracts.supervisor_client import resolve_redis_url

from samdesk_ui import cables as _cables
from samdesk_ui import layout
from samdesk_ui.cables import connected_repo, current_graph, current_graph_name
from samdesk_ui.hosted_model import ModelView, runner_owns_graph
from samdesk_ui.zoom import scaled_size, snap_style

ELLIPSIS = "…"
# How often a board asks whether a graph runner owns its graph (on a worker).
PASSIVE_CHECK_SEC = 3.0

TONE_COLORS: dict[str, tuple[int, int, int, int]] = {
    "success": STATUS_OK,
    "failure": STATUS_FAIL,
    "pending": STATUS_PENDING,
    "warning": STATUS_WARN,
    "muted": MUTED,
}


def color_for(tone: object) -> tuple[int, int, int, int]:
    """The chrome color of a status tone from a board's ``state()``."""
    return TONE_COLORS.get(str(tone or ""), MUTED)


# --- helpers shared by every board ---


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


def hide_pin_spacers(pin: str) -> None:
    """Drop the spacer a pin adds, so the pin can share a row with controls."""
    for spacer in dpg.get_item_children(pin, 1) or ():
        dpg.configure_item(spacer, show=False)


# --- compatibility names ---


class _ModelField:
    """An older attribute name on a board view, read from and written to its model.

    A write goes through ``HostedModel.poke``, so the view renders after it.
    An instance made with ``__new__`` (no model yet; a layout test) keeps the
    value on itself.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self.slot = f"_compat{name}"

    def __get__(self, view: Any, owner: Any = None) -> Any:
        if view is None:
            return self
        hosted = view.__dict__.get("hosted")
        if hosted is None:
            try:
                return view.__dict__[self.slot]
            except KeyError:
                raise AttributeError(self.name) from None
        return getattr(hosted.model, self.name)

    def __set__(self, view: Any, value: Any) -> None:
        hosted = view.__dict__.get("hosted")
        if hosted is None:
            view.__dict__[self.slot] = value
            return
        hosted.poke(lambda model: setattr(model, self.name, value))


def _forwarder(name: str) -> Callable[..., Any]:
    def call(self: "PollBoard", *args: Any, **kwargs: Any) -> Any:
        return self.hosted.poke(lambda model: getattr(model, name)(*args, **kwargs))

    call.__name__ = name
    call.__doc__ = f"``{name}`` on the board's model (an older name; the logic is the model's)."
    return call


# --- the board view ---


class PollBoard(ModelView):
    NODE: ClassVar[str] = ""
    WELL: ClassVar[str] = "ticket_scroll"
    ROW_GROUP: ClassVar[str] = "ticket_row_{}"
    ROW_BUTTON: ClassVar[str] = "ticket_btn_{}"
    live: ClassVar[dict[str, Any]] = {}
    BASE_FIELDS: ClassVar[tuple[str, ...]] = (
        "_current_repo_url",
        "_max_depth",
        "_redis",
        "_conn_phase",
    )
    BASE_METHODS: ClassVar[tuple[str, ...]] = ("_accepts_repo",)
    MODEL_FIELDS: ClassVar[tuple[str, ...]] = ()
    MODEL_METHODS: ClassVar[tuple[str, ...]] = ()
    # Message kinds the legacy ``_fetch_once`` applies at once instead of queueing.
    IMMEDIATE: ClassVar[tuple[str, ...]] = ("client",)
    # Rebuild every row when the order changes (Branch Selector lists in order).
    REBUILD_ON_ORDER: ClassVar[bool] = False

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        for name in (*cls.BASE_FIELDS, *cls.MODEL_FIELDS):
            if name not in cls.__dict__ and not isinstance(
                getattr(cls, name, None), (_ModelField, property)
            ):
                setattr(cls, name, _ModelField(name))
        for name in (*cls.BASE_METHODS, *cls.MODEL_METHODS):
            if name not in cls.__dict__:
                setattr(cls, name, _forwarder(name))

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        self._ui_queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._poll_thread: Optional[threading.Thread] = None
        self._state_lock = threading.Lock()
        self._values = coerce_parameters(parameters)
        self.redis_url = resolve_redis_url()
        self._row_layouts: dict[Any, layout.LayoutScope] = {}
        self._drawn: dict[Any, dict[str, Any]] = {}
        self._zoom = 1.0
        self._built = False
        self._drawn_depth: Optional[int] = None
        self._passive_due = 0.0
        self._passive_busy = False
        super().__init__(parameters)
        # GitHub reads and the claims reader resolve on this view's module
        # first, so a test that patches a name there still intercepts it.
        self.hosted.model.io = sys.modules.get(type(self).__module__)

    def _hosted_options(self) -> dict[str, Any]:
        return {"dispatcher": self._dispatch_through_module}

    def _dispatch_through_module(
        self, client: Any, tag: str, contract: Mapping[str, Any], *, pin: str = "work_order"
    ) -> Any:
        module = sys.modules.get(type(self).__module__)
        dispatch = getattr(module, "dispatch_to_connected_inputs", None)
        if not callable(dispatch):
            dispatch = _cables.dispatch_to_connected_inputs
        return dispatch(client, tag, contract, pin=pin)

    # --- identity ---

    @property
    def _root_tag(self) -> str:
        hosted = self.__dict__.get("hosted")
        if hosted is None:
            return self.__dict__.get("_compat_root_tag", "primary")
        return hosted.tag_prefix

    @_root_tag.setter
    def _root_tag(self, value: str) -> None:
        hosted = self.__dict__.get("hosted")
        if hosted is None:
            self.__dict__["_compat_root_tag"] = str(value)
            return
        hosted.tag_prefix = value

    @property
    def model(self) -> Any:
        """The board's model (the canvas host's copy)."""
        return self.hosted.model

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    # --- binding ---

    def _begin_build(self, tag_prefix: str) -> None:
        self._root_tag = tag_prefix
        self._built = True

    def _finish_build(self, parent: str) -> None:
        """Attach (frame tick, inputs, ``start()``), register, then draw the state."""
        dpg.set_item_user_data(parent, self.attach())
        self.live[self._root_tag] = self
        self._apply_layout()
        self.render(self.state())

    def attach(self) -> Callable[[], None]:
        bus = current_graph()
        if bus is not None:
            self._zoom = float(getattr(bus, "zoom", 1.0) or 1.0)
        return super().attach()

    def evaluate(self, dt: float) -> None:
        self.hosted.evaluate(dt)

    def frame(self, dt: float) -> None:
        _ = dt
        if self._built and not dpg.does_item_exist(self._root_tag):
            return
        # Follow the cables first, so a queued result for a repo the cable has
        # just left is dropped, as the old board did.
        self.hosted.refresh_inputs()
        self._drain_ui_queue()
        self._check_passive()
        if self._built and self._conn_phase == "connecting":
            self._paint_connection()

    def render(self, state: dict[str, Any]) -> None:
        if not self._built or not dpg.does_item_exist(self._root_tag):
            return
        depth = int(state.get("max_depth") or DEFAULT_DEPTH)
        if depth != self._drawn_depth:
            self._drawn_depth = depth
            widget = self._tag("max_depth")
            if dpg.does_item_exist(widget) and dpg.get_value(widget) != depth:
                dpg.set_value(widget, depth)
            self._apply_layout()
        self._render_board(state)
        self._paint_connection()

    def _render_board(self, state: dict[str, Any]) -> None:  # pragma: no cover - boards override
        raise NotImplementedError

    def shutdown(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._poll_thread:
            self._poll_thread.join(timeout=2.0)
            self._poll_thread = None
        super().shutdown()
        if not self.remote:
            self.hosted.model._drop_client()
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

    # --- requests ---

    def poll_remote(self) -> None:
        """POLL_REMOTE: fetch once from the cabled repo (the model runs it on a worker)."""
        self._wake.set()
        self.hosted.refresh_inputs()
        self.request("POLL_REMOTE")

    def _before_press(self) -> None:
        """Right before a press: is a runner hosting this graph now, and are the cables current."""
        self._check_passive(now=True)
        self.hosted.refresh_inputs()

    # --- double hosting ---

    def _check_passive(self, *, now: bool = False) -> None:
        if self.remote:
            return  # a viewer hosts no copy: the runner's model is the only one
        graph = current_graph_name()
        if not graph:
            if self.model.passive:
                self.hosted.poke(lambda model: model.set_passive(""))
            return
        if now:
            self._apply_owned(graph, self.hosted.runner_owned())
            return
        if self._passive_busy or time.monotonic() < self._passive_due:
            return
        self._passive_busy = True
        self._passive_due = time.monotonic() + PASSIVE_CHECK_SEC
        client = self.hosted.redis()

        def done(owned: bool) -> None:
            self._passive_busy = False
            if self.hosted.closed:
                return
            self.hosted.remember_owned(owned)
            self._apply_owned(graph, owned)

        def failed(_exc: BaseException) -> None:
            self._passive_busy = False

        offload.submit(
            lambda: runner_owns_graph(client, graph),
            on_done=done,
            on_error=failed,
            name=f"{self.NODE}.runner_owned",
        )

    def _apply_owned(self, graph: str, owned: bool) -> None:
        reason = PASSIVE_NOTE.format(graph=graph) if owned else ""
        if reason != self.model.passive:
            self.hosted.poke(lambda model: model.set_passive(reason))

    # --- the old worker seams (previews and older tests) ---

    def _connect_redis(self) -> None:
        self.model._connect_redis()

    def _start_services(self) -> None:
        """The poll thread is gone: the model fetches on a worker per poll."""

    def _on_frame(self) -> None:
        """One frame by hand: finished worker results, then the model's frame."""
        offload.drain()
        self.hosted.evaluate(0.0)

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait()
            if self._stop.is_set():
                return
            self._wake.clear()
            try:
                self._fetch_once()
            except Exception as exc:  # noqa: BLE001 - a later poll must still run
                url = self._current_repo_url
                message = f"Poll failed: {exc}"
                log_fe_error(self.NODE, message, exc, instance=self._root_tag)
                self._report_poll_failure(message, exc, url)

    def _fetch_once(self) -> None:
        """One fetch on the calling thread; its messages go on ``_ui_queue``."""
        model = self.model
        for message in model._fetch(model._poll_snapshot()):
            if message and message[0] in self.IMMEDIATE:
                self.hosted.poke(lambda m, message=message: m._apply(message))
            else:
                self._ui_queue.put(message)

    def _report_poll_failure(self, message: str, exc: BaseException, url: str) -> None:
        for item in self.model._failure_messages(message, exc, url):
            self._ui_queue.put(item)

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                message = self._ui_queue.get_nowait()
            except queue.Empty:
                return
            self.hosted.poke(lambda model, message=message: model._apply(message))

    def _sync_url_from_connection(self) -> None:
        """Follow the REPO cable now (the model does this from its input each frame)."""
        url = connected_repo(self._root_tag) or ""
        previous = self._current_repo_url
        if previous == url:
            return
        self._current_repo_url = url
        # The first attach only records the URL; a move or a cut clears.
        if previous:
            self._clear_board()

    def _clear_board(self) -> None:
        self.hosted.poke(lambda model: model._clear_board())

    def _clear_rows(self) -> None:
        self.hosted.poke(lambda model: model._clear_rows())

    def _set_status(self, text: str, color: tuple[int, int, int, int], *extra: Any) -> None:
        self.hosted.poke(lambda model: model._set_status(text, color, *extra))

    # --- status widgets ---

    def _paint_status(self, text: str, tone: object) -> None:
        status = self._tag("status_text")
        if not dpg.does_item_exist(status):
            return
        color = color_for(tone)
        if dpg.get_value(status) != text:
            dpg.set_value(status, text)
        dpg.configure_item(status, color=color)

    def _paint_connection(self) -> None:
        if not self._built:
            return
        phase = self._conn_phase
        if phase == "connecting":
            canonical = STATUS_PENDING
            shown = connecting_lamp(time.monotonic())
        elif phase == "connected":
            canonical = shown = STATUS_OK
        else:
            # No poll yet, no repo, or an error. Red, so the lamp is on the node.
            canonical = shown = STATUS_FAIL
        tag = self._tag("conn_light")
        if not dpg.does_item_exist(tag):
            return
        dpg.configure_item(tag, fill=shown, color=shown)
        dpg.set_item_user_data(tag, canonical)

    def _set_lamp_tip(self, text: str) -> None:
        hover = f"{self._tag('conn_light_dl')}::hover"
        text_tag = f"{hover}::tip_text"
        if dpg.does_item_exist(text_tag):
            if dpg.get_value(text_tag) != text:
                dpg.set_value(text_tag, text)
            return
        if not dpg.does_item_exist(hover):
            return
        tip = f"{hover}::tip"
        if dpg.does_item_exist(tip):
            dpg.delete_item(tip)
        with dpg.tooltip(parent=hover, tag=tip):
            dpg.add_text(text, wrap=layout.W_XL, tag=text_tag)

    # --- tooltips ---

    def _add_tip(self, tag: str, text: str) -> None:
        if dpg.does_item_exist(f"{tag}::tip"):
            return
        with dpg.tooltip(parent=tag, tag=f"{tag}::tip"):
            dpg.add_text(text, wrap=layout.W_XL, tag=f"{tag}::tip_text")

    def _set_tip(self, tag: str, text: str) -> None:
        tip_text = f"{tag}::tip_text"
        if dpg.does_item_exist(tip_text):
            if dpg.get_value(tip_text) != text:
                dpg.set_value(tip_text, text)
            return
        if dpg.does_item_exist(tag):
            self._add_tip(tag, text)

    # --- rows ---

    def _render_rows(self, rows: list[dict[str, Any]]) -> None:
        """Make the well show ``rows`` (each has a ``key``): drop, add, or update."""
        keys = [row["key"] for row in rows]
        if self.REBUILD_ON_ORDER and keys != list(self._drawn):
            for key in list(self._drawn):
                self._drop_row(key)
        wanted = set(keys)
        for key in list(self._drawn):
            if key not in wanted:
                self._drop_row(key)
        for row in rows:
            key = row["key"]
            previous = self._drawn.get(key)
            if previous is None or not dpg.does_item_exist(self._tag(self.ROW_GROUP.format(key))):
                self._drawn[key] = row
                self._add_row(row)
                if self._zoom != 1.0:
                    scope = self._row_layouts.get(key)
                    if scope is not None:
                        scope.apply_zoom(self._zoom)
            elif previous != row:
                self._drawn[key] = row
                self._update_row(row, previous)
            else:
                continue
            self._fit_row_width(key)
            self._label_row(row)
        self._apply_layout()

    def _add_row(self, row: dict[str, Any]) -> None:  # pragma: no cover - boards override
        raise NotImplementedError

    def _update_row(self, row: dict[str, Any], previous: dict[str, Any]) -> None:
        _ = previous
        self._label_row(row)

    def _drop_row(self, key: Any) -> None:
        tag = self._tag(self.ROW_GROUP.format(key))
        if dpg.does_item_exist(tag):
            dpg.delete_item(tag)
        self._drawn.pop(key, None)
        scope = self._row_layouts.pop(key, None)
        if scope is not None:
            scope.release()

    def _label_row(self, row: Any) -> None:
        """Fit the row's ``label`` on its button; the full text is the tooltip."""
        if not isinstance(row, Mapping):
            return
        btn = self._tag(self.ROW_BUTTON.format(row["key"]))
        if not dpg.does_item_exist(btn):
            return
        pad = (2 * layout.FRAME_PADDING[0] + 4) * float(self._zoom)
        btn_w = float(dpg.get_item_configuration(btn).get("width") or 0)
        dpg.configure_item(btn, label=self._fit(str(row.get("label") or ""), btn, max(1.0, btn_w - pad)))

    # --- the well and zoom ---

    def _visible_rows(self) -> int:
        """Rows the well reserves. MAX_DEPTH is claimed up front.

        More rows than that still seat, and the list scrolls. Nothing is
        dropped, and fewer rows do not shrink the node.
        """
        return int(self._max_depth)

    def _filled_rows(self) -> int:
        drawn = self.__dict__.get("_drawn")
        if drawn is not None and self._built:
            return len(drawn)
        try:
            return len(self._rows)  # type: ignore[attr-defined]
        except (AttributeError, TypeError):
            return 0

    def _on_depth_changed(self, sender, app_data, user_data=None) -> None:
        _ = user_data
        depth = clamp_depth(app_data if app_data is not None else dpg.get_value(sender))
        if dpg.does_item_exist(sender) and dpg.get_value(sender) != depth:
            dpg.set_value(sender, depth)
        self.request(SET_MAX_DEPTH, depth=depth)

    def _sync_depth_widget(self) -> None:
        """A depth typed or set with no callback (a test, a tool) reaches the model."""
        widget = self._tag("max_depth")
        if not dpg.does_item_exist(widget):
            return
        depth = clamp_depth(dpg.get_value(widget))
        if depth != int(self._max_depth):
            self.request(SET_MAX_DEPTH, depth=depth)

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
        height = reserved_pad_height(self._filled_rows(), self._visible_rows(), self._zoom)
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

    def _flex_cells(self) -> tuple:
        """Fixed cells beside each row's flex button (Branch Selector has a lamp)."""
        return ()

    def _fit_row_width(self, key: Any) -> None:
        btn = self._tag(self.ROW_BUTTON.format(key))
        if dpg.does_item_exist(btn):
            dpg.configure_item(
                btn, width=layout.fitted_flex_width(self._flex_cells(), layout.W_XL, self._zoom)
            )

    def _fit_row_widths(self) -> None:
        """Match each row to the well's inner width after pixel snapping.

        Scaling the lamp and the label independently is a pixel wider than the
        padded well at some wheel steps (0.909), which scrolls the row sideways.
        """
        for key in list(self.__dict__.get("_drawn") or ()):
            self._fit_row_width(key)

    def _apply_zoom(self, zoom: float) -> None:
        self._zoom = float(zoom)
        self._layout.apply_zoom(self._zoom)
        for scope in self._row_layouts.values():
            scope.apply_zoom(self._zoom)
        self._fit_row_widths()
        self._apply_layout()
        for row in list(self._drawn.values()):
            self._label_row(row)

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
