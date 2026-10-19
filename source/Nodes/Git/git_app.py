"""Git — a GIT source. Broadcasts one repo URL on a GIT out pin."""

from __future__ import annotations

import queue
import threading
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import clear_fe_error, layout, log_fe_error
from samdesk_contracts.cables import add_git_pin, current_graph, pin_tag
from samdesk_contracts.chrome import MUTED, STATUS_FAIL, STATUS_OK
from samdesk_contracts.human_gate import check_repo, parse_github_repo
from samdesk_contracts.parameters import coerce_parameters

POLL_INTERVAL_SEC = 3.0
PARAM_GIT_URL = "GIT_URL"

DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = layout.ROW_H + 2 * layout.NODE_PADDING[1]

COLOR_OK = STATUS_OK
COLOR_ERR = STATUS_FAIL
COLOR_DIM = MUTED

_LIVE: dict[str, "GitNode"] = {}


class GitNode:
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

        # The URL and the lamp share the GIT source row, same seating as the
        # sinks. An unlabeled pin keeps a second line from spelling "git".
        pin = add_git_pin(tag_prefix, role="out", node="git", caption="")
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
                            "tooltip": "GitHub repo url, broadcast on the GIT pin. Enter to apply.",
                        },
                    ),
                    (
                        "lamp",
                        layout.LAMP,
                        self._tag("conn_light_dl"),
                        {
                            "dot": self._tag("conn_light"),
                            "color": COLOR_DIM,
                            "tooltip": "green: repo reachable · red: unreachable · grey: no url",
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
            bus.write(pin_tag(self._root_tag, "git", "out"), url)

    def _on_url_changed(self, sender, app_data, user_data=None) -> None:
        self._publish()
        self._set_conn_light(COLOR_ERR)

    def _set_conn_light(self, color: tuple[int, int, int, int]) -> None:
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
            if not url:
                clear_fe_error("git", instance=self._root_tag)
                self._ui_queue.put(("conn", COLOR_DIM))
                self._stop.wait(POLL_INTERVAL_SEC)
                continue
            parsed = parse_github_repo(url)
            if not parsed:
                log_fe_error("git", "Unsupported GitHub URL", instance=self._root_tag)
                self._ui_queue.put(("conn", COLOR_ERR))
                self._stop.wait(POLL_INTERVAL_SEC)
                continue
            owner, repo = parsed
            ok, err = check_repo(owner, repo)
            if ok:
                clear_fe_error("git", instance=self._root_tag)
            else:
                log_fe_error("git", err or "Connection failed", instance=self._root_tag)
            self._ui_queue.put(("conn", COLOR_OK if ok else COLOR_ERR))
            self._stop.wait(POLL_INTERVAL_SEC)

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                kind, color = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "conn" and not self._lamp_locked:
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
    GitNode(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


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
