"""Model view — a searchable catalog and a depth queue. Logic lives in ``model_model``.

Left: a provider filter (cursor or anthropic), a search field, then every
model that provider lists (the Cursor SDK or the Anthropic list). Picking one
adds it to the depth queue. Right: the queue length, then the queue. Clicking
a row broadcasts that model on the MODEL pin. The row that is the output is
highlighted. A lamp is not a selection.

The view renders the model's state (``catalog``, ``short_list``, ``chosen``,
``depth``) and forwards input: a dropdown pick sends ``SELECT_MODEL``, a row
click ``USE_MODEL``, the incrementor ``set_depth``. The search text is
view-local; it narrows the dropdown with ``matching_models``.
"""

from __future__ import annotations

import threading
from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_ui import layout
from samdesk_ui.cables import add_model_pin
from samdesk_ui.hosted_model import ModelView
from samdesk_contracts.chrome import NODE_SELECTED, PAPER, mix_rgba
from samdesk_ui.zoom import scaled_size, snap_style

from model_model import (  # noqa: F401 - re-exported for older callers and tests
    DEFAULT_DEPTH,
    MAX_DEPTH_LIMIT,
    PARAM_CHOSEN,
    DEFAULT_PROVIDER,
    PARAM_MAX_DEPTH,
    PARAM_SHORT_LIST,
    PROVIDERS,
    ModelModel,
    catalog_entries,
    clamp_depth,
    list_sdk_models,
    matching_models,
)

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


class ModelNode(ModelView):
    model_class = ModelModel

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        self._query = ""
        self._row_scopes: list[layout.LayoutScope] = []
        self._zoom = 1.0
        self._built = False
        self._drawn: dict[str, Any] = {}
        # Kept for older callers that stopped the catalog thread before poking
        # the catalog. The catalog now loads on the model's worker.
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # --- reads of the model (older callers use these names) ---------------

    @property
    def _chosen(self) -> str:
        return str(self.state()["chosen"])

    @property
    def _depth(self) -> int:
        return int(self.state()["depth"])

    @property
    def _short(self) -> list[str]:
        return list(self.state()["short_list"])

    @property
    def _catalog(self) -> list[str]:
        return list(self.state()["catalog"])

    @_catalog.setter
    def _catalog(self, names: list[str]) -> None:
        """Hand the model a catalog, as its worker would (previews and tests)."""
        self.hosted.poke(lambda model: model._catalog_loaded(list(names)))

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
        depth = self._depth
        pin = add_model_pin(tag_prefix, role="out", node="Model", caption="")
        for spacer in dpg.get_item_children(pin, 1) or ():
            dpg.configure_item(spacer, show=False)
        with self._layout, dpg.group(parent=pin, tag=self._tag("body")) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            with dpg.group(horizontal=True, tag=self._tag("columns")):
                with dpg.group(tag=self._tag("catalog_col")):
                    layout.combo(
                        self._tag("catalog_col"),
                        self._tag("provider"),
                        list(PROVIDERS),
                        COL,
                        default_value=str(self.state().get("provider") or DEFAULT_PROVIDER),
                        callback=self._on_provider,
                        tooltip="provider filter — cursor or anthropic models",
                    )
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
                        default_value=depth,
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
                        depth,
                        width=COL,
                        scope=layout.LayoutScope(),
                    )
                    dpg.bind_item_theme(self._tag("queue"), layout.node_body_theme())
                    dpg.configure_item(self._tag("queue"), no_scrollbar=True)
        self._built = True
        self._drawn = {}
        _LIVE[tag_prefix] = self
        dpg.set_item_user_data(parent, self.attach())

    # --- view ---------------------------------------------------------------

    def render(self, state: dict[str, Any]) -> None:
        if not self._built:
            return
        drawn = self._drawn
        catalog = list(state.get("catalog") or [])
        if drawn.get("catalog") != catalog:
            drawn["catalog"] = catalog
            self._show_catalog(catalog)
        provider = str(state.get("provider") or DEFAULT_PROVIDER)
        if drawn.get("provider") != provider:
            drawn["provider"] = provider
            tag = self._tag("provider")
            if dpg.does_item_exist(tag):
                dpg.set_value(tag, provider)
        depth = int(state.get("depth") or DEFAULT_DEPTH)
        short = list(state.get("short_list") or [])
        chosen = str(state.get("chosen") or "")
        if drawn.get("depth") != depth:
            tag = self._tag("max_depth")
            if dpg.does_item_exist(tag):
                dpg.set_value(tag, depth)
        if drawn.get("depth") != depth or drawn.get("short") != short:
            drawn["depth"], drawn["short"], drawn["chosen"] = depth, short, chosen
            self._rebuild_queue(short, chosen, depth)
            self._apply_layout(depth, len(short))
        elif drawn.get("chosen") != chosen:
            drawn["chosen"] = chosen
            self._paint_choice(short, chosen)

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

    def _show_catalog(self, catalog: Optional[list[str]] = None) -> None:
        if not self._built:
            return
        if catalog is None:
            catalog = list(self.state()["catalog"])
        shown = matching_models(catalog, self._query)
        current = ""
        tag = self._tag("catalog")
        if dpg.does_item_exist(tag):
            current = str(dpg.get_value(tag) or "")
        self._fill("catalog", shown, current if current in shown else "")

    # --- input --------------------------------------------------------------

    def select_model(self, model: object) -> bool:
        """Add ``model`` to the depth queue. A repeat moves it to the newest end."""
        return bool(self.request("SELECT_MODEL", model=str(model or "")))

    def use_model(self, model: object) -> bool:
        """Broadcast ``model`` when it is on the depth queue."""
        return bool(self.request("USE_MODEL", model=str(model or "")))

    def list_models(self) -> list[str]:
        return list(self.request("LIST_MODELS"))

    def short_list(self) -> list[str]:
        return list(self.request("SHORT_LIST"))

    def _on_search(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self._query = str(app_data or "")
        self._show_catalog()

    def _on_provider(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self.request("set_provider", provider=str(app_data or ""))

    def _on_catalog(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self.select_model(app_data)

    def _on_queue_click(self, sender, app_data, user_data=None) -> None:
        _ = sender, app_data
        self.use_model(user_data)

    def _on_depth(self, sender, app_data, user_data=None) -> None:
        _ = user_data
        value = app_data if app_data is not None else dpg.get_value(sender)
        self.request("set_depth", depth=clamp_depth(value))

    # --- the queue well ---------------------------------------------------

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

    def _rebuild_queue(self, short: list[str], chosen: str, depth: int) -> None:
        if not self._ui_alive():
            return
        self._clear_rows()
        parent = self._tag("queue")
        for index, model in enumerate(short):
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
        self._paint_choice(short, chosen)
        self._label_rows(short)
        self._hold_depth(len(short), depth)

    def _paint_choice(self, short: list[str], chosen: str) -> None:
        if not self._ui_alive():
            return
        idle = _queue_theme()
        selected = _selected_theme()
        for index, model in enumerate(short):
            btn = self._tag(f"queue_btn_{index}")
            if not dpg.does_item_exist(btn):
                continue
            dpg.bind_item_theme(btn, selected if model == chosen else idle)

    def _apply_zoom(self, zoom: float) -> None:
        self._zoom = float(zoom)
        self._layout.apply_zoom(self._zoom)
        for scope in self._row_scopes:
            scope.apply_zoom(self._zoom)
        state = self.state()
        self._apply_layout(int(state["depth"]), len(state["short_list"]))
        self._label_rows(list(state["short_list"]))

    def _apply_layout(self, depth: int, filled: int) -> None:
        scroll = self._tag("queue")
        if not dpg.does_item_exist(scroll):
            return
        dpg.configure_item(
            scroll,
            width=scaled_size(COL, self._zoom),
            height=layout.fitted_well_height(depth, self._zoom),
        )
        self._hold_depth(filled, depth)

    def _hold_depth(self, filled: int, depth: int) -> None:
        """Fill the rows the depth reserved that no model is using.

        A child window publishes no screen rect, so the unused part of the
        queue would not hold the node open. The filler sits under the rows.
        """
        scroll = self._tag("queue")
        pad = self._tag("queue_pad")
        if not dpg.does_item_exist(scroll):
            return
        height = _reserved_pad_height(filled, depth, self._zoom)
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

    def _label_rows(self, short: list[str]) -> None:
        for index, model in enumerate(short):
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

    def shutdown(self) -> None:
        self._built = False
        self._stop.set()
        for scope in self._row_scopes:
            scope.release()
        self._row_scopes.clear()
        _LIVE.pop(self._root_tag, None)
        super().shutdown()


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
    return node.hosted.parameters()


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
        if state == "long":
            node._query = "opus"
            search = node._tag("search")
            if dpg.does_item_exist(search):
                dpg.set_value(search, "opus")
        node._catalog = list(models) + ["composer-2.5 fast=false", "grok-4.7"]
        node._show_catalog()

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
