"""Git API Tracker — remaining hourly GitHub REST requests.

A POLL input calls ``refresh`` once. Nothing polls on a timer. The read is
``GET /rate_limit``, which GitHub does not count against that hourly quota.
"""

from __future__ import annotations

import math
import queue
import threading
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from megadesk_contracts import layout
from megadesk_contracts.cables import add_poll_pin, current_graph
from megadesk_contracts.chrome import MUTED, STATUS_LIVE, STATUS_WARN, mix_rgba, scale_rgb
from megadesk_contracts.human_gate import github_request

READOUT_W = layout.W_L
ROW_H = layout.ROW_H
DEFAULT_WIDTH = READOUT_W + layout.ITEM_SPACING[0] + layout.LAMP + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = ROW_H + 2 * layout.NODE_PADDING[1]

IDLE_TEXT = "—"
# At or under a tenth of the hourly budget, the lamp warns.
_LOW_FRACTION = 10

_LAMP = {
    "idle": MUTED,
    "ok": STATUS_LIVE,
    "low": STATUS_WARN,
    "bad": STATUS_WARN,
}

_LIVE: dict[str, "GitApiTrackerNode"] = {}


def _count(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _core_bucket(payload: object) -> dict | None:
    """Hourly REST bucket. ``resources.core``, else the legacy ``rate`` object."""
    if not isinstance(payload, dict):
        return None
    resources = payload.get("resources")
    if isinstance(resources, dict):
        core = resources.get("core")
        if isinstance(core, dict):
            return core
    rate = payload.get("rate")
    if isinstance(rate, dict):
        return rate
    return None


def _is_low(remaining: int, limit: int | None) -> bool:
    if remaining <= 0:
        return True
    if limit is not None and limit > 0:
        return remaining * _LOW_FRACTION <= limit
    return remaining < 100


def _fault(err: str) -> tuple[str, str]:
    text = (err or "").lower()
    if "token" in text or text.startswith("http 401"):
        return "no token", "bad"
    if "rate limit" in text:
        return "0", "low"
    if "timed out" in text or "timeout" in text:
        return "timeout", "bad"
    return "error", "bad"


def _read_hourly_remaining() -> tuple[str, str]:
    """``(label, level)`` for one rate-limit read. Level is ok, low, or bad."""
    ok, payload, err = github_request("GET", "/rate_limit")
    if not ok:
        return _fault(err)
    bucket = _core_bucket(payload)
    remaining = _count(bucket.get("remaining")) if bucket is not None else None
    if remaining is None or remaining < 0:
        return "error", "bad"
    limit = _count(bucket.get("limit")) if bucket is not None else None
    level = "low" if _is_low(remaining, limit) else "ok"
    return str(remaining), level


class GitApiTrackerNode:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        _ = parameters
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._ui_queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._level = "idle"
        self._phase = 0.0

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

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

        poll_pin = add_poll_pin(
            tag_prefix,
            role="in",
            node="git_api_tracker",
            on_pulse=self.refresh,
            caption="",
        )
        layout.tooltip(poll_pin, "refresh the hourly limit")

        with self._layout, dpg.node_attribute(
            parent=parent, attribute_type=dpg.mvNode_Attr_Static
        ) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            layout.list_row(
                body,
                self._tag("rate_row"),
                [
                    (
                        "input",
                        READOUT_W,
                        self._tag("remaining"),
                        {
                            "default_value": IDLE_TEXT,
                            "readonly": True,
                            "tooltip": "hourly git requests left",
                        },
                    ),
                    (
                        "lamp",
                        layout.LAMP,
                        self._tag("rate_light_dl"),
                        {
                            "dot": self._tag("rate_light"),
                            "color": MUTED,
                            "tooltip": "cyan: requests left · pulsing amber: running low · steady amber: read failed · grey: waiting for a poll",
                        },
                    ),
                ],
            )

        dpg.set_item_user_data(parent, self.attach())
        self._ensure_thread()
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
        self._drain()
        if self._level != "low":
            return
        self._phase += dt
        wave = 0.5 + 0.5 * math.sin(self._phase * math.tau)
        color = mix_rgba(scale_rgb(STATUS_WARN, 0.35), STATUS_WARN, 0.25 + 0.75 * wave)
        self._set_lamp(color)

    def refresh(self) -> None:
        """Read the hourly limit once. A POLL input calls this."""
        self._ensure_thread()
        self._wake.set()

    def _ensure_thread(self) -> None:
        if self._stop.is_set():
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._loop, name="git-api-tracker", daemon=True
        )
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait()
            if self._stop.is_set():
                return
            self._wake.clear()
            self._ui_queue.put(_read_hourly_remaining())

    def _drain(self) -> None:
        latest: tuple[str, str] | None = None
        while True:
            try:
                latest = self._ui_queue.get_nowait()
            except queue.Empty:
                break
        if latest is not None:
            self._apply(*latest)

    def _apply(self, text: str, level: str) -> None:
        self._level = level
        tag = self._tag("remaining")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, text)
        if level != "low":
            self._set_lamp(_LAMP.get(level, MUTED))
        else:
            self._set_lamp(STATUS_WARN)

    def _set_lamp(self, color: tuple[int, int, int, int]) -> None:
        tag = self._tag("rate_light")
        if dpg.does_item_exist(tag):
            dpg.configure_item(tag, fill=color, color=color)

    def shutdown(self) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        _LIVE.pop(self._root_tag, None)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    GitApiTrackerNode(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def refresh(tag_prefix: str) -> None:
    """REFRESH. Read the hourly limit once on the hosted node."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return
    node.refresh()


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake readouts for ``scripts/node_preview.py``. ``None``: state does not apply."""
    if state == "empty":
        return {}
    samples = {
        "one": ("4821", "ok"),
        "long": ("12", "low"),
    }
    sample = samples.get(state)
    if sample is None:
        return None
    text, level = sample

    def feed(tag_prefix: str) -> None:
        node = _LIVE.get(tag_prefix)
        if node is None:
            return
        node._apply(text, level)

    return {"feed": feed}
