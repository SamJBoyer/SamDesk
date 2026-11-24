"""GH Access Node — a REPO output and a TARGET output.

Broadcasts one repository URL on the repo pin, and the branch chosen in the
dropdown on the target pin. The branch list comes from GitHub on the same
poll that lights the connection lamp.
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import clear_fe_error, log_fe_error
from samdesk_ui import layout
from samdesk_ui.cables import (
    add_repo_pin,
    add_target_pin,
    broadcast_repo,
    broadcast_target,
    current_graph,
)
from samdesk_contracts.chrome import (
    CONNECTION_LAMP_TIP,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
    connecting_lamp,
)
from samdesk_contracts.human_gate import check_repo, list_branches, parse_github_repo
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
PARAM_BRANCH = "BRANCH"

DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    2 * layout.ROW_H + layout.ITEM_SPACING[1] + 2 * layout.NODE_PADDING[1]
)

COLOR_OK = STATUS_OK
COLOR_ERR = STATUS_FAIL
COLOR_PENDING = STATUS_PENDING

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


def _budget_wait(
    result: object, *, failed: bool, rate_limited: bool, has_etag: bool
) -> float:
    """Seconds until the next call, from one GitHub result's budget fields."""
    return poll_wait_sec(
        remaining=getattr(result, "remaining", None),
        rate_limited=rate_limited,
        reset_at=getattr(result, "reset_at", None),
        retry_after=getattr(result, "retry_after", None),
        failed=failed,
        has_etag=has_etag,
    )


def _branch_view(result: object) -> tuple[bool, bool, bool, object, str]:
    """``(ok, rate_limited, not_modified, names, error)`` for ``list_branches``."""
    seq = result if isinstance(result, tuple) else ()
    ok = bool(seq[0]) if seq else False
    names = seq[1] if len(seq) > 1 else None
    err = str(seq[2]) if len(seq) > 2 and seq[2] else ""
    rate_limited = bool(getattr(result, "rate_limited", False)) or (
        "rate limit" in err.lower()
    )
    return ok, rate_limited, bool(getattr(result, "not_modified", False)), names, err


def _repo_view(result: object) -> tuple[bool, bool, str]:
    """``(ok, rate_limited, error)`` for a ``check_repo`` result."""
    pair = result if isinstance(result, tuple) else ()
    ok = bool(pair[0]) if pair else False
    err = str(pair[1]) if len(pair) > 1 and pair[1] else ""
    rate_limited = bool(getattr(result, "rate_limited", False)) or (
        "rate limit" in err.lower()
    )
    return ok, rate_limited, err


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
        self._branch = values.get(PARAM_BRANCH, "").strip()
        self._ui_queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._poll_thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._lamp_locked = False
        self._etag = ""
        self._etag_url = ""
        self._branch_etag = ""
        self._branch_etag_url = ""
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

        # The URL row lives on the REPO output. The branch row lives on the
        # TARGET output. Unlabeled pins keep a second line from spelling the kind.
        repo_pin = add_repo_pin(tag_prefix, role="out", node="GhAccessNode", caption="")
        target_pin = add_target_pin(tag_prefix, role="out", node="GhAccessNode", caption="")
        for pin in (repo_pin, target_pin):
            for spacer in dpg.get_item_children(pin, 1) or ():
                dpg.configure_item(spacer, show=False)
        saved_branch = self._branch
        with self._layout:
            with dpg.group(parent=repo_pin, tag=self._tag("url_host")) as body:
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
                                "tooltip": "GitHub repo url, broadcast on the repo pin. Enter to apply.",
                            },
                        ),
                        (
                            "lamp",
                            layout.LAMP,
                            self._tag("conn_light_dl"),
                            {
                                "dot": self._tag("conn_light"),
                                "color": COLOR_ERR,
                                "tooltip": CONNECTION_LAMP_TIP,
                            },
                        ),
                    ],
                )
            with dpg.group(parent=target_pin, tag=self._tag("branch_host")) as branch_body:
                dpg.bind_item_theme(branch_body, layout.node_body_theme())
                layout.list_row(
                    branch_body,
                    self._tag("branch_row"),
                    [
                        (
                            "combo",
                            layout.FLEX,
                            self._tag("branch"),
                            {
                                "items": [saved_branch] if saved_branch else [],
                                "default_value": saved_branch,
                                "callback": self._on_branch_changed,
                                "tooltip": "branch on this repo, broadcast on the target pin",
                            },
                        ),
                        (
                            "spacer",
                            layout.LAMP,
                            self._tag("branch_pad"),
                            {},
                        ),
                    ],
                )

        dpg.set_item_user_data(parent, self.attach())
        if (self._current_repo_url or "").strip():
            self._set_conn_light(COLOR_PENDING)
        else:
            self._set_conn_light(COLOR_ERR, "idle")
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
        self._drain_ui_queue()
        self._publish()
        self._pulse_connection()

    def _field(self, suffix: str) -> str:
        tag = self._tag(suffix)
        if not dpg.does_item_exist(tag):
            return ""
        return str(dpg.get_value(tag) or "").strip()

    def _publish(self) -> None:
        url = self._field("git_url")
        branch = self._field("branch")
        with self._lock:
            if dpg.does_item_exist(self._tag("git_url")):
                self._current_repo_url = url
            else:
                url = self._current_repo_url
            if dpg.does_item_exist(self._tag("branch")):
                self._branch = branch
            else:
                branch = self._branch
        broadcast_repo(self._root_tag, url)
        broadcast_target(self._root_tag, branch)

    def set_gh_url(self, url: str) -> None:
        """set_gh_url. Broadcast this GitHub URL on the repo pin. Blank clears it."""
        text = str(url or "").strip()
        tag = self._tag("git_url")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, text)
        with self._lock:
            changed = text != self._current_repo_url
            self._current_repo_url = text
            self._etag = ""
            self._etag_url = ""
            self._branch_etag = ""
            self._branch_etag_url = ""
            if changed:
                self._branch = ""
        if changed:
            branch_tag = self._tag("branch")
            if dpg.does_item_exist(branch_tag):
                dpg.configure_item(branch_tag, items=[])
                dpg.set_value(branch_tag, "")
        self._publish()
        self._wake.set()
        # Pending until this check returns. An empty field is red, and still idle.
        if text:
            self._set_conn_light(COLOR_PENDING)
        else:
            self._set_conn_light(COLOR_ERR, "idle")

    def get_remote_status(self) -> str:
        """get_remote_status. The connection lamp: idle, checking, reachable, unreachable.

        A rate limit is unreachable. The canvas log names it.
        """
        return self._remote_status

    def _on_url_changed(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self.set_gh_url("" if app_data is None else app_data)

    def _on_branch_changed(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        text = "" if app_data is None else str(app_data).strip()
        tag = self._tag("branch")
        if dpg.does_item_exist(tag) and str(dpg.get_value(tag) or "").strip() != text:
            dpg.set_value(tag, text)
        with self._lock:
            self._branch = text
        self._publish()

    def _set_conn_light(
        self, color: tuple[int, int, int, int], status: Optional[str] = None
    ) -> None:
        if status is None:
            status = {
                COLOR_OK: "reachable",
                COLOR_ERR: "unreachable",
                COLOR_PENDING: "checking",
            }.get(tuple(color), "idle")
        self._remote_status = status
        self._paint_dot(color, remember=True)

    def _paint_dot(self, color: tuple[int, int, int, int], *, remember: bool) -> None:
        tag = self._tag("conn_light")
        if not dpg.does_item_exist(tag):
            return
        dpg.configure_item(tag, fill=color, color=color)
        if remember:
            dpg.set_item_user_data(tag, color)

    def _pulse_connection(self) -> None:
        """Checking is pulsing blue. The stored color stays the full blue."""
        if self._lamp_locked or self._remote_status != "checking":
            return
        self._paint_dot(connecting_lamp(time.monotonic()), remember=False)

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
                branch_etag = (
                    self._branch_etag if url and self._branch_etag_url == url else ""
                )
            if not url:
                clear_fe_error("GhAccessNode", instance=self._root_tag)
                self._ui_queue.put(("conn", COLOR_ERR, "", "idle"))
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
            branch_result = None
            ok, rate_limited, _err = _repo_view(result)
            if (ok or bool(getattr(result, "not_modified", False))) and not rate_limited:
                branch_result = list_branches(
                    owner, repo, if_none_match=branch_etag
                )
            self._apply_check(url, result, branch_result)

    def _apply_check(
        self, url: str, result: object, branch_result: object = None
    ) -> None:
        ok, rate_limited, err = _repo_view(result)
        not_modified = bool(getattr(result, "not_modified", False))
        if not_modified or ok:
            clear_fe_error("GhAccessNode", instance=self._root_tag)
            color = COLOR_OK
            message = ""
        elif rate_limited:
            message = "Rate limit exceeded"
            log_fe_error("GhAccessNode", message, instance=self._root_tag)
            color = COLOR_ERR
        else:
            message = err or "Connection failed"
            log_fe_error("GhAccessNode", message, instance=self._root_tag)
            color = COLOR_ERR
        branch_names = None
        branch_failed = False
        branch_rate = False
        if branch_result is not None:
            b_ok, branch_rate, b_fresh, b_names, b_err = _branch_view(branch_result)
            if branch_rate:
                color = COLOR_ERR
                log_fe_error("GhAccessNode", "Rate limit exceeded", instance=self._root_tag)
            elif not b_ok:
                branch_failed = True
                color = COLOR_ERR
                log_fe_error(
                    "GhAccessNode",
                    b_err or "Failed to list branches",
                    instance=self._root_tag,
                )
            elif b_fresh or b_names is None:
                branch_names = None
            elif isinstance(b_names, list):
                branch_names = [str(name) for name in b_names if str(name).strip()]
            else:
                branch_failed = True
                color = COLOR_ERR
                log_fe_error(
                    "GhAccessNode", "Failed to list branches", instance=self._root_tag
                )
        etag = str(getattr(result, "etag", "") or "")
        branch_etag = (
            str(getattr(branch_result, "etag", "") or "")
            if branch_result is not None
            else ""
        )
        with self._lock:
            if self._current_repo_url == url:
                if etag:
                    self._etag = etag
                    self._etag_url = url
                elif message and not rate_limited:
                    self._etag = ""
                    self._etag_url = ""
                has_etag = bool(self._etag) and self._etag_url == url
                if branch_result is not None:
                    if branch_etag and not branch_failed:
                        self._branch_etag = branch_etag
                        self._branch_etag_url = url
                    elif branch_failed:
                        self._branch_etag = ""
                        self._branch_etag_url = ""
                    branch_has_etag = (
                        bool(self._branch_etag) and self._branch_etag_url == url
                    )
                else:
                    branch_has_etag = False
            else:
                has_etag = False
                branch_has_etag = False
        self._ui_queue.put(("conn", color, url))
        if branch_names is not None:
            self._ui_queue.put(("branches", branch_names, url))
        wait = _budget_wait(
            result,
            failed=bool(message) and not rate_limited,
            rate_limited=rate_limited,
            has_etag=has_etag,
        )
        if branch_result is not None:
            wait = max(
                wait,
                _budget_wait(
                    branch_result,
                    failed=branch_failed,
                    rate_limited=branch_rate,
                    has_etag=branch_has_etag,
                ),
            )
        self._wait(wait)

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

    def _show_branches(self, names: list[str]) -> None:
        """Replace the dropdown. A selection that is no longer listed is cleared."""
        tag = self._tag("branch")
        if not dpg.does_item_exist(tag):
            return
        selected = str(dpg.get_value(tag) or "").strip()
        if selected not in names:
            selected = ""
        dpg.configure_item(tag, items=list(names))
        dpg.set_value(tag, selected)
        with self._lock:
            self._branch = selected

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                item = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if not item or self._lamp_locked:
                continue
            kind = item[0]
            with self._lock:
                current = self._current_repo_url
            if len(item) > 2 and item[2] != current:
                continue
            if kind == "conn":
                status = item[3] if len(item) > 3 else None
                if status is None:
                    self._set_conn_light(item[1])
                else:
                    self._set_conn_light(item[1], status)
            elif kind == "branches":
                self._show_branches(list(item[1] or []))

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
    branch_tag = f"{tag_prefix}::branch"
    branch = ""
    if dpg.does_item_exist(branch_tag):
        branch = str(dpg.get_value(branch_tag) or "").strip()
    return {
        PARAM_GIT_URL: str(dpg.get_value(tag) or "").strip(),
        PARAM_BRANCH: branch,
    }


_PREVIEW_URLS = {
    "one": ("https://github.com/acme/widgets", COLOR_OK, "main", ["dev", "main"]),
    "long": (
        "https://github.com/acme-industrial-automation/an-unusually-long-repository-name",
        COLOR_ERR,
        "main",
        ["main"],
    ),
}


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply."""
    if state == "empty":
        return {}
    if state not in _PREVIEW_URLS:
        return None
    url, color, branch, names = _PREVIEW_URLS[state]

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
        node._show_branches(list(names))
        branch_tag = node._tag("branch")
        if dpg.does_item_exist(branch_tag):
            dpg.set_value(branch_tag, branch)
            node._branch = branch

    return {
        "parameters": {PARAM_GIT_URL: url, PARAM_BRANCH: branch},
        "feed": feed,
    }
