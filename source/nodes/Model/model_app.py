"""Model — three dropdowns and a MODEL source.

Left: every model the Cursor SDK lists. Picking one adds it to the short list.
Center: that short list, capped by a depth queue.
Right: the one model from the short list that the MODEL pin broadcasts.
"""

from __future__ import annotations

import queue
import threading
from typing import Mapping, Optional, Sequence

import dearpygui.dearpygui as dpg
from samdesk_contracts import layout, log_fe_error
from samdesk_contracts.cables import add_model_pin, current_graph, pin_tag
from samdesk_contracts.parameters import coerce_parameters
from samdesk_contracts.wire.factory import format_model

PARAM_MAX_DEPTH = "MAX_DEPTH"
PARAM_SHORT_LIST = "SHORT_LIST"
PARAM_CHOSEN = "CHOSEN"

DEFAULT_DEPTH = 2
MAX_DEPTH_LIMIT = 20
COMBO_W = layout.W_S
DEPTH_W = layout.W_XS
_GAPS = 3 * layout.ITEM_SPACING[0]
DEFAULT_WIDTH = 3 * COMBO_W + DEPTH_W + _GAPS + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = layout.ROW_H + 2 * layout.NODE_PADDING[1]
_SPLIT = "|"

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
        log_fe_error("model", "could not list models", exc)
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


class ModelNode:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        values = coerce_parameters(parameters)
        self._depth = _clamp_depth(values.get(PARAM_MAX_DEPTH, "") or DEFAULT_DEPTH)
        self._short = self._trim(_split_saved(values.get(PARAM_SHORT_LIST, "")))
        chosen = str(values.get(PARAM_CHOSEN, "") or "").strip()
        self._chosen = chosen if chosen in self._short else (self._short[-1] if self._short else "")
        self._catalog: list[str] = []
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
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
        pin = add_model_pin(tag_prefix, role="out", node="model", caption="")
        for spacer in dpg.get_item_children(pin, 1) or ():
            dpg.configure_item(spacer, show=False)
        with self._layout, dpg.group(parent=pin, tag=self._tag("row_host")) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            layout.list_row(
                body,
                self._tag("model_row"),
                [
                    (
                        "combo",
                        COMBO_W,
                        self._tag("catalog"),
                        {
                            "items": self._catalog or [""],
                            "default_value": "",
                            "callback": self._on_catalog,
                            "tooltip": "every model — pick to add it to the short list",
                        },
                    ),
                    (
                        "combo",
                        COMBO_W,
                        self._tag("short"),
                        {
                            "items": self._short or [""],
                            "default_value": self._short[-1] if self._short else "",
                            "tooltip": "short list",
                        },
                    ),
                    (
                        "combo",
                        COMBO_W,
                        self._tag("chosen"),
                        {
                            "items": self._short or [""],
                            "default_value": self._chosen,
                            "callback": self._on_chosen,
                            "tooltip": "model in use",
                        },
                    ),
                    (
                        "int",
                        DEPTH_W,
                        self._tag("max_depth"),
                        {
                            "default_value": self._depth,
                            "min_value": 1,
                            "max_value": MAX_DEPTH_LIMIT,
                            "min_clamped": True,
                            "max_clamped": True,
                            "callback": self._on_depth,
                            "tooltip": "short list depth",
                        },
                    ),
                ],
            )
        dpg.set_item_user_data(parent, self.attach())
        self._publish()
        self._start()
        _LIVE[tag_prefix] = self

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            bus.attach(
                key,
                evaluate=self.evaluate,
                apply_zoom=self._layout.apply_zoom,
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
                self._fill("catalog", self._catalog, "")

    def _fill(self, suffix: str, items: list[str], value: str) -> None:
        tag = self._tag(suffix)
        if not dpg.does_item_exist(tag):
            return
        shown = items or [""]
        dpg.configure_item(tag, items=shown)
        if value in shown:
            dpg.set_value(tag, value)

    def _publish(self) -> None:
        bus = current_graph()
        if bus is None:
            return
        bus.write(pin_tag(self._root_tag, "model", "out"), self._chosen)

    def _refresh_lists(self) -> None:
        tail = self._short[-1] if self._short else ""
        self._fill("short", self._short, tail)
        if self._chosen not in self._short:
            self._chosen = tail
        self._fill("chosen", self._short, self._chosen)
        self._publish()

    def select_model(self, model: object) -> bool:
        """Add ``model`` to the short list. A repeat moves it to the newest end."""
        text = str(model or "").strip()
        if not text:
            return False
        items = [item for item in self._short if item != text]
        items.append(text)
        self._short = self._trim(items)
        if not self._chosen or self._chosen not in self._short:
            self._chosen = text if text in self._short else (self._short[-1] if self._short else "")
        self._refresh_lists()
        return text in self._short

    def use_model(self, model: object) -> bool:
        """Broadcast ``model`` when it is on the short list."""
        text = str(model or "").strip()
        if text not in self._short:
            return False
        self._chosen = text
        self._fill("chosen", self._short, self._chosen)
        self._publish()
        return True

    def _on_catalog(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self.select_model(app_data)

    def _on_chosen(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self.use_model(app_data)

    def _on_depth(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self._depth = _clamp_depth(app_data)
        self._short = self._trim(self._short)
        self._refresh_lists()

    def list_models(self) -> list[str]:
        return list(self._catalog)

    def short_list(self) -> list[str]:
        return list(self._short)

    def shutdown(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=0.2)
            self._thread = None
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
    """SHORT_LIST. Models on the short list, oldest first."""
    node = _LIVE.get(tag_prefix)
    return [] if node is None else node.short_list()


def select_model(tag_prefix: str, model: object) -> bool:
    """SELECT_MODEL. Add ``model`` to the short list."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.select_model(model)


def use_model(tag_prefix: str, model: object) -> bool:
    """USE_MODEL. Broadcast ``model`` from the short list."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.use_model(model)


def read_parameters(tag_prefix: str) -> dict[str, str]:
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    depth_tag = f"{tag_prefix}::max_depth"
    depth = node._depth
    if dpg.does_item_exist(depth_tag):
        depth = _clamp_depth(dpg.get_value(depth_tag))
    return {
        PARAM_MAX_DEPTH: str(depth),
        PARAM_SHORT_LIST: _SPLIT.join(node.short_list()),
        PARAM_CHOSEN: node._chosen,
    }
