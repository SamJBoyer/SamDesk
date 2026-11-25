"""Model — a searchable catalog and a depth queue.

Left: a search field, then every model the Cursor SDK lists. Picking one
adds it to the depth queue. Right: the queue length, then the queue. Clicking
a row broadcasts that model on the MODEL pin. The row that is the output is
highlighted. A lamp is not a selection.
"""

from __future__ import annotations

import queue
import threading
from typing import Mapping, Optional, Sequence

import dearpygui.dearpygui as dpg
from samdesk_contracts import log_fe_error
from samdesk_ui import layout
from samdesk_ui.cables import add_model_pin, current_graph, pin_tag
from samdesk_contracts.chrome import NODE_SELECTED, PAPER, mix_rgba
from samdesk_contracts.parameters import coerce_parameters
from samdesk_contracts.wire.factory import format_model
from samdesk_ui.zoom import scaled_size, snap_style

PARAM_MAX_DEPTH = "MAX_DEPTH"
PARAM_SHORT_LIST = "SHORT_LIST"
PARAM_CHOSEN = "CHOSEN"

DEFAULT_DEPTH = 2
MAX_DEPTH_LIMIT = 20
COL = layout.W_XL
_GAPS = layout.ITEM_SPACING[0]
DEFAULT_WIDTH = 2 * COL + _GAPS + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    layout.ROW_H
    + layout.ITEM_SPACING[1]
    + layout.well_height(DEFAULT_DEPTH)
    + 2 * layout.NODE_PADDING[1]
)
_SPLIT = "|"
ELLIPSIS = "…"
_QUEUE_THEME = "model::queue_row"
_SELECTED_THEME = "model::queue_selected"

_LIVE: dict[str, "ModelNode"] = {}


def _clamp_depth(value: object) -> int:
    try:
        depth = int(value)
    except (TypeError, ValueError):
        return DEFAULT_DEPTH
    return max(1, min(MAX_DEPTH_LIMIT, depth))


def _field(obj: object, name: str, default: object = "") -> object:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def matching_models(catalog: Sequence[str], query: str) -> list[str]:
    """Catalog entries whose text contains ``query``. Blank query keeps all."""
    names = [str(item) for item in catalog if str(item).strip()]
    text = str(query or "").strip().lower()
    if not text:
        return names
    return [item for item in names if text in item.lower()]


def catalog_entries(models: Sequence[object]) -> list[str]:
    """Wire strings for SDK models, one per variant, parameters included."""
    seen: list[str] = []

    def add(text: str) -> None:
        if text and text not in seen:
            seen.append(text)

    for model in models or []:
        model_id = str(_field(model, "id") or "").strip()
        if not model_id:
            continue
        variants = list(_field(model, "variants") or [])
        if variants:
            for variant in variants:
                params = []
                for param in list(_field(variant, "params") or []):
                    params.append(
                        (str(_field(param, "id") or ""), str(_field(param, "value") or ""))
                    )
                add(format_model(model_id, params))
            continue
        add(model_id)
        parameters = list(_field(model, "parameters") or [])
        if len(parameters) != 1:
            continue
        param = parameters[0]
        pid = str(_field(param, "id") or "")
        for value in list(_field(param, "values") or []):
            raw = str(_field(value, "value") or "").strip()
            if raw:
                add(format_model(model_id, [(pid, raw)]))
    return seen


def list_sdk_models() -> list[object]:
    """Models this account can use. Empty when the SDK cannot be asked."""
    try:
        from samdesk_contracts import get_secret

        key = get_secret("CURSOR_API_KEY")
    except Exception:  # noqa: BLE001
        return []
    if not key:
        return []
    try:
        from cursor_sdk import Client
    except ImportError:
        return []
    client = None
    try:
        client = Client.launch_bridge(timeout=20)
        return list(client.models.list(api_key=key) or [])
    except Exception as exc:  # noqa: BLE001
        log_fe_error("Model", "could not list models", exc)
        return []
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass


def _split_saved(value: str) -> list[str]:
    out: list[str] = []
    for part in str(value or "").split(_SPLIT):
        text = part.strip()
        if text and text not in out:
            out.append(text)
    return out


def _reserved_pad_height(filled: int, shown: int, zoom: float) -> int:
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


def _queue_theme() -> str:
    """Queue rows read as a list: the model name starts at the left."""
    if dpg.does_item_exist(_QUEUE_THEME):
        return _QUEUE_THEME
    with dpg.theme(tag=_QUEUE_THEME):
        with dpg.theme_component(dpg.mvButton):
            dpg.add_theme_style(dpg.mvStyleVar_ButtonTextAlign, 0.0, 0.5)
    return _QUEUE_THEME


def _selected_theme() -> str:
    """The output row is a highlighted body. A lamp is not a selection."""
    if dpg.does_item_exist(_SELECTED_THEME):
        return _SELECTED_THEME
    with dpg.theme(tag=_SELECTED_THEME):
        with dpg.theme_component(dpg.mvButton):
            dpg.add_theme_style(dpg.mvStyleVar_ButtonTextAlign, 0.0, 0.5)
            dpg.add_theme_color(dpg.mvThemeCol_Button, NODE_SELECTED)
            dpg.add_theme_color(
                dpg.mvThemeCol_ButtonHovered, mix_rgba(NODE_SELECTED, PAPER, 0.14)
            )
            dpg.add_theme_color(
                dpg.mvThemeCol_ButtonActive, mix_rgba(NODE_SELECTED, PAPER, 0.24)
            )
            dpg.add_theme_color(dpg.mvThemeCol_Text, PAPER)
    return _SELECTED_THEME


class ModelNode:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        values = coerce_parameters(parameters)
        self._depth = _clamp_depth(values.get(PARAM_MAX_DEPTH, "") or DEFAULT_DEPTH)
        self._short = self._trim(_split_saved(values.get(PARAM_SHORT_LIST, "")))
        chosen = str(values.get(PARAM_CHOSEN, "") or "").strip()
        self._chosen = chosen if chosen in self._short else (self._short[-1] if self._short else "")
        self._catalog: list[str] = []
        self._query = ""
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._row_scopes: list[layout.LayoutScope] = []
        self._zoom = 1.0
        self._built = False
        self._ui_queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def _trim(self, items: list[str]) -> list[str]:
        depth = _clamp_depth(self._depth)
        if len(items) <= depth:
            return list(items)
        return list(items[-depth:])

    def _ui_alive(self) -> bool:
        # Dear PyGui segfaults if asked before a context exists. Headless
        # callers (select / use with no board) never built a queue.
        if not self._built:
            return False
        try:
            return dpg.does_item_exist(self._tag("queue"))
        except Exception:  # noqa: BLE001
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
        _ = width, height
        pin = add_model_pin(tag_prefix, role="out", node="Model", caption="")
        for spacer in dpg.get_item_children(pin, 1) or ():
            dpg.configure_item(spacer, show=False)
        with self._layout, dpg.group(parent=pin, tag=self._tag("body")) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            with dpg.group(horizontal=True, tag=self._tag("columns")):
                with dpg.group(tag=self._tag("catalog_col")):
                    layout.text_input(
                        self._tag("catalog_col"),
                        self._tag("search"),
                        COL,
                        hint="search",
                        callback=self._on_search,
                        tooltip="filter the model list",
                    )
                    layout.combo(
                        self._tag("catalog_col"),
                        self._tag("catalog"),
                        [""],
                        COL,
                        callback=self._on_catalog,
                        tooltip="every model — pick to add it to the depth queue",
                    )
                with dpg.group(tag=self._tag("queue_col")):
                    layout.int_input(
                        self._tag("queue_col"),
                        self._tag("max_depth"),
                        COL,
                        default_value=self._depth,
                        min_value=1,
                        max_value=MAX_DEPTH_LIMIT,
                        min_clamped=True,
                        max_clamped=True,
                        callback=self._on_depth,
                        tooltip="depth queue length — steps change how many models it keeps",
                    )
                    # The well is not on ``self._layout``. Its height is the
                    # depth, which changes only when the incrementor does.
                    layout.list_well(
                        self._tag("queue_col"),
                        self._tag("queue"),
                        self._depth,
                        width=COL,
                        scope=layout.LayoutScope(),
                    )
                    dpg.bind_item_theme(self._tag("queue"), layout.node_body_theme())
                    dpg.configure_item(self._tag("queue"), no_scrollbar=True)
        self._built = True
        dpg.set_item_user_data(parent, self.attach())
        self._rebuild_queue()
        self._apply_layout()
        self._publish()
        self._start()
        _LIVE[tag_prefix] = self

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            self._zoom = float(getattr(bus, "zoom", 1.0) or 1.0)
            bus.attach(
                key,
                evaluate=self.evaluate,
                apply_zoom=self._apply_zoom,
                zoomable=self.zoomable_items(),
            )

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def evaluate(self, dt: float) -> None:
        _ = dt
        self._drain()
        self._publish()

    def _start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._load_catalog, name="model-catalog", daemon=True)
        self._thread.start()

    def _load_catalog(self) -> None:
        if self._stop.is_set():
            return
        names = catalog_entries(list_sdk_models())
        if names and not self._stop.is_set():
            self._ui_queue.put(("catalog", names))

    def _drain(self) -> None:
        while True:
            try:
                kind, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                return
            if kind == "catalog":
                self._catalog = list(payload)
                self._show_catalog()

    def _fill(self, suffix: str, items: list[str], value: str) -> None:
        tag = self._tag(suffix)
        if not dpg.does_item_exist(tag):
            return
        shown = items or [""]
        dpg.configure_item(tag, items=shown)
        if value in shown:
            dpg.set_value(tag, value)
        else:
            dpg.set_value(tag, "")

    def _show_catalog(self) -> None:
        shown = matching_models(self._catalog, self._query)
        current = ""
        tag = self._tag("catalog")
        if dpg.does_item_exist(tag):
            current = str(dpg.get_value(tag) or "")
        self._fill("catalog", shown, current if current in shown else "")

    def _publish(self) -> None:
        bus = current_graph()
        if bus is None:
            return
        bus.write(pin_tag(self._root_tag, "model", "out"), self._chosen)

    def _sync_queue(self) -> None:
        if self._chosen not in self._short:
            self._chosen = self._short[-1] if self._short else ""
        if self._ui_alive():
            self._rebuild_queue()
            self._apply_layout()
        self._publish()

    def select_model(self, model: object) -> bool:
        """Add ``model`` to the depth queue. A repeat moves it to the newest end."""
        text = str(model or "").strip()
        if not text:
            return False
        items = [item for item in self._short if item != text]
        items.append(text)
        self._short = self._trim(items)
        if not self._chosen or self._chosen not in self._short:
            self._chosen = text if text in self._short else (self._short[-1] if self._short else "")
        self._sync_queue()
        return text in self._short

    def use_model(self, model: object) -> bool:
        """Broadcast ``model`` when it is on the depth queue."""
        text = str(model or "").strip()
        if text not in self._short:
            return False
        self._chosen = text
        self._paint_choice()
        self._publish()
        return True

    def _on_search(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self._query = str(app_data or "")
        self._show_catalog()

    def _on_catalog(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self.select_model(app_data)

    def _on_queue_click(self, sender, app_data, user_data=None) -> None:
        _ = sender, app_data
        self.use_model(user_data)

    def _on_depth(self, sender, app_data, user_data=None) -> None:
        _ = user_data
        self._depth = _clamp_depth(app_data if app_data is not None else dpg.get_value(sender))
        if dpg.does_item_exist(sender):
            dpg.set_value(sender, self._depth)
        self._short = self._trim(self._short)
        self._sync_queue()

    def _clear_rows(self) -> None:
        parent = self._tag("queue")
        prefix = self._tag("queue_row_")
        if dpg.does_item_exist(parent):
            for child in list(dpg.get_item_children(parent, 1) or []):
                alias = ""
                try:
                    alias = str(dpg.get_item_alias(child) or "")
                except Exception:  # noqa: BLE001
                    alias = ""
                if alias.startswith(prefix):
                    dpg.delete_item(child)
        for scope in self._row_scopes:
            scope.release()
        self._row_scopes.clear()

    def _rebuild_queue(self) -> None:
        if not self._ui_alive():
            return
        self._clear_rows()
        parent = self._tag("queue")
        for index, model in enumerate(self._short):
            scope = layout.LayoutScope()
            self._row_scopes.append(scope)
            layout.list_row(
                parent,
                self._tag(f"queue_row_{index}"),
                [
                    (
                        "button",
                        layout.FLEX,
                        self._tag(f"queue_btn_{index}"),
                        {
                            "label": model,
                            "callback": self._on_queue_click,
                            "user_data": model,
                            "tooltip": f"{model}\nbroadcast this model",
                        },
                    ),
                ],
                scope=scope,
            )
            if self._zoom != 1.0:
                scope.apply_zoom(self._zoom)
        self._paint_choice()
        self._label_rows()
        self._hold_depth()

    def _paint_choice(self) -> None:
        if not self._ui_alive():
            return
        idle = _queue_theme()
        selected = _selected_theme()
        for index, model in enumerate(self._short):
            btn = self._tag(f"queue_btn_{index}")
            if not dpg.does_item_exist(btn):
                continue
            dpg.bind_item_theme(btn, selected if model == self._chosen else idle)

    def _apply_zoom(self, zoom: float) -> None:
        self._zoom = float(zoom)
        self._layout.apply_zoom(self._zoom)
        for scope in self._row_scopes:
            scope.apply_zoom(self._zoom)
        self._apply_layout()
        self._label_rows()

    def _apply_layout(self) -> None:
        scroll = self._tag("queue")
        if not dpg.does_item_exist(scroll):
            return
        dpg.configure_item(
            scroll,
            width=scaled_size(COL, self._zoom),
            height=layout.fitted_well_height(self._depth, self._zoom),
        )
        self._hold_depth()

    def _hold_depth(self) -> None:
        """Fill the rows the depth reserved that no model is using.

        A child window publishes no screen rect, so the unused part of the
        queue would not hold the node open. The filler sits under the rows.
        """
        scroll = self._tag("queue")
        pad = self._tag("queue_pad")
        if not dpg.does_item_exist(scroll):
            return
        height = _reserved_pad_height(len(self._short), self._depth, self._zoom)
        if height <= 0:
            if dpg.does_item_exist(pad):
                dpg.delete_item(pad)
            return
        pad_x = int(snap_style(layout.FRAME_PADDING[0] * self._zoom, layout.FRAME_PADDING[0]))
        width = max(1, scaled_size(COL, self._zoom) - 2 * pad_x)
        if dpg.does_item_exist(pad):
            dpg.configure_item(pad, width=width, height=height)
            dpg.move_item(pad, parent=scroll)
            return
        dpg.add_drawlist(parent=scroll, tag=pad, width=width, height=height)

    def _label_rows(self) -> None:
        for index, model in enumerate(self._short):
            btn = self._tag(f"queue_btn_{index}")
            if not dpg.does_item_exist(btn):
                continue
            pad = (2 * layout.FRAME_PADDING[0] + 4) * float(self._zoom)
            btn_w = float(dpg.get_item_configuration(btn).get("width") or 0)
            dpg.configure_item(btn, label=self._fit(model, btn, max(1.0, btn_w - pad)))

    def _fit(self, text: str, item: str, width: float) -> str:
        """``text`` shortened with an ellipsis so it fits ``width`` px."""
        font = 0
        cur = item
        while cur and dpg.does_item_exist(cur):
            try:
                bound = dpg.get_item_font(cur)
            except Exception:  # noqa: BLE001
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
        return cut + ELLIPSIS if cut else ELLIPSIS

    def list_models(self) -> list[str]:
        return list(self._catalog)

    def short_list(self) -> list[str]:
        return list(self._short)

    def shutdown(self) -> None:
        self._built = False
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=0.2)
            self._thread = None
        for scope in self._row_scopes:
            scope.release()
        self._row_scopes.clear()
        _LIVE.pop(self._root_tag, None)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    ModelNode(parameters).build_ui(parent, tag_prefix=tag_prefix, width=width, height=height)


def list_models(tag_prefix: str) -> list[str]:
    """LIST_MODELS. Catalog strings. Empty when that tag is not hosted."""
    node = _LIVE.get(tag_prefix)
    return [] if node is None else node.list_models()


def short_list(tag_prefix: str) -> list[str]:
    """SHORT_LIST. Models on the depth queue, oldest first."""
    node = _LIVE.get(tag_prefix)
    return [] if node is None else node.short_list()


def select_model(tag_prefix: str, model: object) -> bool:
    """SELECT_MODEL. Add ``model`` to the depth queue."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.select_model(model)


def use_model(tag_prefix: str, model: object) -> bool:
    """USE_MODEL. Broadcast ``model`` from the depth queue."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.use_model(model)


def read_parameters(tag_prefix: str) -> dict[str, str]:
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    depth_tag = f"{tag_prefix}::max_depth"
    depth = node._depth
    if node._built and dpg.does_item_exist(depth_tag):
        depth = _clamp_depth(dpg.get_value(depth_tag))
    return {
        PARAM_MAX_DEPTH: str(depth),
        PARAM_SHORT_LIST: _SPLIT.join(node.short_list()),
        PARAM_CHOSEN: node._chosen,
    }


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply."""
    if state == "empty":
        return {}
    models = _PREVIEW.get(state)
    if not models:
        return None
    depth = max(DEFAULT_DEPTH, len(models))

    def feed(tag_prefix: str) -> None:
        node = _LIVE.get(tag_prefix)
        if node is None:
            return
        node._stop.set()
        thread = node._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=0.2)
        while True:
            try:
                node._ui_queue.get_nowait()
            except queue.Empty:
                break
        node._catalog = list(models) + ["composer-2.5 fast=false", "grok-4.7"]
        if state == "long":
            node._query = "opus"
            search = node._tag("search")
            if dpg.does_item_exist(search):
                dpg.set_value(search, "opus")
        node._show_catalog()
        node._rebuild_queue()

    return {
        "parameters": {
            PARAM_MAX_DEPTH: str(depth),
            PARAM_SHORT_LIST: _SPLIT.join(models),
            PARAM_CHOSEN: models[0],
        },
        "feed": feed,
    }


_PREVIEW = {
    "one": ["grok-4.7"],
    "many": [
        "composer-2.5 fast=true",
        "grok-4.6 effort=xhigh fast=true",
        "claude-opus-5-5 effort=low",
    ],
    "long": ["claude-opus-5-5 context=300k effort=medium fast=false"],
}
