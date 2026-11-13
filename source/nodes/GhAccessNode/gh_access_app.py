"""GH Access Node — a GH source. Broadcasts one repo URL on a GH out pin."""

from __future__ import annotations

import queue
import threading
import time
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import clear_fe_error, log_fe_error
from samdesk_ui import layout
from samdesk_ui.cables import add_gh_pin, current_graph, pin_tag
from samdesk_contracts.chrome import (
    MUTED,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
    STATUS_WARN,
)
from samdesk_contracts.human_gate import check_repo, parse_github_repo
from samdesk_contracts.parameters import coerce_parameters

# Steady cadence after the first check has an ETag. A 304 does not spend the
# shared GitHub budget, so this stays short. Counted failures wait longer.
POLL_INTERVAL_SEC = 3.0
POLL_BACKOFF_SEC = 60.0
POLL_MAX_BACKOFF_SEC = 3600.0
# Below this, a check that cannot be conditional yields the token to the
# gates and the factories instead of polling every few seconds.
RATE_LIMIT_SLOW_BELOW = 100
_WAKE_SLICE_SEC = 0.25
PARAM_GIT_URL = "GIT_URL"

DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = layout.ROW_H + 2 * layout.NODE_PADDING[1]

COLOR_OK = STATUS_OK
COLOR_ERR = STATUS_FAIL
COLOR_PENDING = STATUS_PENDING
COLOR_WARN = STATUS_WARN
COLOR_DIM = MUTED

_LIVE: dict[str, "GhAccessNode"] = {}


def poll_wait_sec(
    *,
    remaining: Optional[float] = None,
    rate_limited: bool = False,
    reset_at: Optional[float] = None,
    retry_after: Optional[float] = None,
    failed: bool = False,
    has_etag: bool = False,
    now: Optional[float] = None,
) -> float:
    """Seconds until the next repo check.

    A conditional check stays on ``POLL_INTERVAL_SEC``. A counted failure, or
    a low ``X-RateLimit-Remaining`` when the next call cannot send
    ``If-None-Match``, waits ``POLL_BACKOFF_SEC``. A rate-limited response
    waits until ``X-RateLimit-Reset`` (or ``Retry-After``), and never longer
    than one hour.
    """
    if rate_limited:
        clock = time.time() if now is None else now
        reset = _as_float(reset_at)
        if reset is not None:
            wait = reset - clock
            if wait > 0:
                return _clamp_wait(wait)
        delay = _as_float(retry_after)
        if delay is not None and delay > 0:
            return _clamp_wait(delay)
        return POLL_BACKOFF_SEC
    if failed:
        return POLL_BACKOFF_SEC
    left = _as_float(remaining)
    if left is not None and left < RATE_LIMIT_SLOW_BELOW and not has_etag:
        return POLL_BACKOFF_SEC
    return POLL_INTERVAL_SEC


def _clamp_wait(seconds: float) -> float:
    if seconds < POLL_INTERVAL_SEC:
        return POLL_INTERVAL_SEC
    if seconds > POLL_MAX_BACKOFF_SEC:
        return POLL_MAX_BACKOFF_SEC
    return seconds


def _as_float(value: object) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


class GhAccessNode:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        values = coerce_parameters(parameters)
        self._current_repo_url = values.get(PARAM_GIT_URL, "").strip()
        self._ui_queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._poll_thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._lamp_locked = False
        self._etag = ""
        self._etag_url = ""
        self._wake = threading.Event()
        self._remote_status = "idle"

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

        # The URL and the lamp share the GH source row, same seating as the
        # sinks. An unlabeled pin keeps a second line from spelling "gh".
        pin = add_gh_pin(tag_prefix, role="out", node="GhAccessNode", caption="")
        for spacer in dpg.get_item_children(pin, 1) or ():
            dpg.configure_item(spacer, show=False)
        with self._layout, dpg.group(parent=pin, tag=self._tag("url_host")) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            layout.list_row(
                body,
                self._tag("url_row"),
                [
                    (
                        "input",
                        layout.FLEX,
                        self._tag("git_url"),
                        {
                            "default_value": self._current_repo_url,
                            "hint": "https://github.com/owner/repo",
                            "callback": self._on_url_changed,
                            "on_enter": True,
                            "tooltip": "GitHub repo url, broadcast on the gh pin. Enter to apply.",
                        },
                    ),
                    (
                        "lamp",
                        layout.LAMP,
                        self._tag("conn_light_dl"),
                        {
                            "dot": self._tag("conn_light"),
                            "color": COLOR_DIM,
                            "tooltip": (
                                "green: repo reachable · blue: checking · "
                                "orange: rate limited · red: unreachable · grey: no url"
                            ),
                        },
                    ),
                ],
            )

        dpg.set_item_user_data(parent, self.attach())
        self._start_services()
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
        self._publish()
        self._drain_ui_queue()

    def _publish(self) -> None:
        tag = self._tag("git_url")
        url = ""
        if dpg.does_item_exist(tag):
            url = (dpg.get_value(tag) or "").strip()
        with self._lock:
            self._current_repo_url = url
        bus = current_graph()
        if bus is not None:
            bus.write(pin_tag(self._root_tag, "gh", "out"), url)

    def set_gh_url(self, url: str) -> None:
        """set_gh_url. Broadcast this GitHub URL on the gh pin. Blank clears it."""
        text = str(url or "").strip()
        tag = self._tag("git_url")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, text)
        with self._lock:
            self._current_repo_url = text
            self._etag = ""
            self._etag_url = ""
        bus = current_graph()
        if bus is not None:
            bus.write(pin_tag(self._root_tag, "gh", "out"), text)
        self._wake.set()
        # Pending until this check returns. An empty field stays idle.
        self._set_conn_light(COLOR_DIM if not text else COLOR_PENDING)

    def get_remote_status(self) -> str:
        """get_remote_status. The connection lamp: idle, checking, reachable, rate_limited, unreachable."""
        return self._remote_status

    def _on_url_changed(self, sender, app_data, user_data=None) -> None:
        self.set_gh_url("" if app_data is None else app_data)

    def _set_conn_light(self, color: tuple[int, int, int, int]) -> None:
        self._remote_status = {
            COLOR_OK: "reachable",
            COLOR_ERR: "unreachable",
            COLOR_PENDING: "checking",
            COLOR_WARN: "rate_limited",
            COLOR_DIM: "idle",
        }.get(tuple(color), "idle")
        tag = self._tag("conn_light")
        if dpg.does_item_exist(tag):
            dpg.configure_item(tag, fill=color, color=color)
            dpg.set_item_user_data(tag, color)

    def _start_services(self) -> None:
        if self._poll_thread and self._poll_thread.is_alive():
            return
        self._stop.clear()
        self._poll_thread = threading.Thread(
            target=self._poll_loop, name="git-poll", daemon=True
        )
        self._poll_thread.start()

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                url = self._current_repo_url
                etag = self._etag if url and self._etag_url == url else ""
            if not url:
                clear_fe_error("GhAccessNode", instance=self._root_tag)
                self._ui_queue.put(("conn", COLOR_DIM, ""))
                self._wait(POLL_INTERVAL_SEC)
                continue
            parsed = parse_github_repo(url)
            if not parsed:
                log_fe_error("GhAccessNode", "Unsupported GitHub URL", instance=self._root_tag)
                self._ui_queue.put(("conn", COLOR_ERR, url))
                self._wait(POLL_INTERVAL_SEC)
                continue
            owner, repo = parsed
            result = check_repo(owner, repo, if_none_match=etag)
            self._apply_check(url, result)

    def _apply_check(self, url: str, result: object) -> None:
        pair = result if isinstance(result, tuple) else ()
        ok = bool(pair[0]) if pair else False
        err = str(pair[1]) if len(pair) > 1 and pair[1] else ""
        rate_limited = bool(getattr(result, "rate_limited", False)) or (
            "rate limit" in err.lower()
        )
        not_modified = bool(getattr(result, "not_modified", False))
        if not_modified or ok:
            clear_fe_error("GhAccessNode", instance=self._root_tag)
            color = COLOR_OK
            message = ""
        elif rate_limited:
            message = "Rate limit exceeded"
            log_fe_error("GhAccessNode", message, instance=self._root_tag)
            color = COLOR_WARN
        else:
            message = err or "Connection failed"
            log_fe_error("GhAccessNode", message, instance=self._root_tag)
            color = COLOR_ERR
        etag = str(getattr(result, "etag", "") or "")
        with self._lock:
            if self._current_repo_url == url:
                if etag:
                    self._etag = etag
                    self._etag_url = url
                elif message and not rate_limited:
                    self._etag = ""
                    self._etag_url = ""
                has_etag = bool(self._etag) and self._etag_url == url
            else:
                has_etag = False
        self._ui_queue.put(("conn", color, url))
        self._wait(
            poll_wait_sec(
                remaining=getattr(result, "remaining", None),
                rate_limited=rate_limited,
                reset_at=getattr(result, "reset_at", None),
                retry_after=getattr(result, "retry_after", None),
                failed=bool(message) and not rate_limited,
                has_etag=has_etag,
            )
        )

    def _wait(self, seconds: float) -> None:
        """Sleep, but wake when the URL changes or the node is closing."""
        deadline = time.monotonic() + max(0.0, seconds)
        while not self._stop.is_set():
            if self._wake.is_set():
                self._wake.clear()
                return
            left = deadline - time.monotonic()
            if left <= 0:
                return
            self._stop.wait(min(left, _WAKE_SLICE_SEC))

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                item = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if not item or item[0] != "conn" or self._lamp_locked:
                continue
            color = item[1]
            if len(item) > 2:
                with self._lock:
                    current = self._current_repo_url
                if item[2] != current:
                    continue
            self._set_conn_light(color)

    def shutdown(self) -> None:
        self._stop.set()
        if self._poll_thread is not None:
            self._poll_thread.join(timeout=2.0)
            self._poll_thread = None
        _LIVE.pop(self._root_tag, None)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    GhAccessNode(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def set_gh_url(tag_prefix: str, url: str) -> None:
    """set_gh_url on the hosted node ``tag_prefix``."""
    node = _LIVE.get(tag_prefix)
    if node is not None:
        node.set_gh_url(url)


def get_remote_status(tag_prefix: str) -> str:
    """get_remote_status on the hosted node ``tag_prefix``. Empty when it is gone."""
    node = _LIVE.get(tag_prefix)
    return "" if node is None else node.get_remote_status()


def read_parameters(tag_prefix: str) -> dict[str, str]:
    tag = f"{tag_prefix}::git_url"
    if not dpg.does_item_exist(tag):
        return {}
    return {PARAM_GIT_URL: (dpg.get_value(tag) or "").strip()}


_PREVIEW_URLS = {
    "one": ("https://github.com/acme/widgets", COLOR_OK),
    "long": (
        "https://github.com/acme-industrial-automation/an-unusually-long-repository-name",
        COLOR_ERR,
    ),
}


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply."""
    if state == "empty":
        return {}
    if state not in _PREVIEW_URLS:
        return None
    url, color = _PREVIEW_URLS[state]

    def feed(tag_prefix: str) -> None:
        node = _LIVE.get(tag_prefix)
        if node is None:
            return
        # The poll thread may already have queued its own color, and a call
        # still inside the GitHub timeout can queue another after we return.
        # Lock the lamp first so a late result cannot replace the fixture.
        node._lamp_locked = True
        node._stop.set()
        thread = node._poll_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        while True:
            try:
                node._ui_queue.get_nowait()
            except queue.Empty:
                break
        node._set_conn_light(color)

    return {"parameters": {PARAM_GIT_URL: url}, "feed": feed}
