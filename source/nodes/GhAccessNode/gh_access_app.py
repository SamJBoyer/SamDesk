"""GH Access Node view: the URL field, the lamp and the branch dropdown.

Logic lives in ``gh_access_model``: the repo URL, the branch, the GitHub poll
(ETags, rate limits) and the branch list. The view renders the model's state
(``url``, ``branch``, ``branches``, ``status``) and forwards input: Enter in
the URL field sends ``set_gh_url``, a dropdown pick sends ``set_branch``. The
pulsing of the lamp while a check runs is view-only motion.
"""

from __future__ import annotations

import queue
import time
from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_ui import layout
from samdesk_ui.cables import add_repo_pin, add_target_pin
from samdesk_ui.hosted_model import ModelView
from samdesk_contracts.chrome import (
    CONNECTION_LAMP_TIP,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
    connecting_lamp,
)

from gh_access_model import (  # noqa: F401 - re-exported for older callers and tests
    PARAM_BRANCH,
    PARAM_GIT_URL,
    POLL_BACKOFF_SEC,
    POLL_INTERVAL_SEC,
    POLL_MAX_BACKOFF_SEC,
    RATE_LIMIT_SLOW_BELOW,
    GhAccessModel,
    poll_wait_sec,
)

DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    2 * layout.ROW_H + layout.ITEM_SPACING[1] + 2 * layout.NODE_PADDING[1]
)

COLOR_OK = STATUS_OK
COLOR_ERR = STATUS_FAIL
COLOR_PENDING = STATUS_PENDING

_LAMP = {
    "idle": COLOR_ERR,
    "checking": COLOR_PENDING,
    "reachable": COLOR_OK,
    "unreachable": COLOR_ERR,
}

_LIVE: dict[str, "GhAccessNode"] = {}


class GhAccessNode(ModelView):
    model_class = GhAccessModel

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        self._lamp_locked = False
        self._status = "idle"
        # Lamp paints from outside the model (a preview fixture, an older
        # caller). ``_drain_ui_queue`` applies them unless the lamp is locked.
        self._ui_queue: queue.Queue = queue.Queue()
        self._drawn_url: Optional[str] = None
        self._drawn_branch: Optional[str] = None
        self._drawn_items: Optional[list[str]] = None
        self._url_handlers: int | str | None = None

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
        state = self.state()

        # The URL row lives on the REPO output. The branch row lives on the
        # TARGET output. Unlabeled pins keep a second line from spelling the kind.
        repo_pin = add_repo_pin(tag_prefix, role="out", node="GhAccessNode", caption="")
        target_pin = add_target_pin(tag_prefix, role="out", node="GhAccessNode", caption="")
        for pin in (repo_pin, target_pin):
            for spacer in dpg.get_item_children(pin, 1) or ():
                dpg.configure_item(spacer, show=False)
        saved_branch = str(state["branch"])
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
                                "default_value": str(state["url"]),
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

        # A URL typed and then left by clicking away applies like Enter.
        url_tag = self._tag("git_url")
        if dpg.does_item_exist(url_tag):
            with dpg.item_handler_registry() as handlers:
                dpg.add_item_deactivated_after_edit_handler(callback=self._on_url_left)
            dpg.bind_item_handler_registry(url_tag, handlers)
            self._url_handlers = handlers
        self._drawn_url = str(state["url"])
        self._drawn_branch = saved_branch
        self._drawn_items = [saved_branch] if saved_branch else []
        dpg.set_item_user_data(parent, self.attach())
        _LIVE[tag_prefix] = self

    # --- view ---------------------------------------------------------------

    def render(self, state: dict[str, Any]) -> None:
        if self._lamp_locked:
            return
        status = str(state.get("status") or "idle")
        self._set_conn_light(_LAMP.get(status, COLOR_ERR), status)
        url = str(state.get("url") or "")
        if url != self._drawn_url:
            self._drawn_url = url
            tag = self._tag("git_url")
            if dpg.does_item_exist(tag):
                dpg.set_value(tag, url)
        branch = str(state.get("branch") or "")
        names = [str(name) for name in state.get("branches") or []]
        items = names or ([branch] if branch else [])
        tag = self._tag("branch")
        if not dpg.does_item_exist(tag):
            return
        if items != self._drawn_items:
            self._drawn_items = items
            dpg.configure_item(tag, items=list(items))
        if branch != self._drawn_branch or str(dpg.get_value(tag) or "") != branch:
            self._drawn_branch = branch
            dpg.set_value(tag, branch)

    def frame(self, dt: float) -> None:
        _ = dt
        self._drain_ui_queue()
        self._pulse_connection()

    def _on_url_changed(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self.set_gh_url("" if app_data is None else app_data)

    def _on_url_left(self, sender=None, app_data=None, user_data=None) -> None:
        """Focus left the URL field after an edit. Apply it unless it is the URL already set."""
        _ = sender, app_data, user_data
        tag = self._tag("git_url")
        if not dpg.does_item_exist(tag):
            return
        text = str(dpg.get_value(tag) or "").strip()
        if text != str(self.state()["url"]):
            self.set_gh_url(text)

    def _on_branch_changed(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        text = "" if app_data is None else str(app_data).strip()
        self.request("set_branch", branch=text)

    def set_gh_url(self, url: str) -> None:
        """set_gh_url on the hosted model."""
        self.request("set_gh_url", url=str(url or ""))

    def get_remote_status(self) -> str:
        """get_remote_status on the hosted model."""
        return str(self.request("get_remote_status"))

    def _set_conn_light(
        self, color: tuple[int, int, int, int], status: Optional[str] = None
    ) -> None:
        if status is None:
            status = {
                COLOR_OK: "reachable",
                COLOR_ERR: "unreachable",
                COLOR_PENDING: "checking",
            }.get(tuple(color), "idle")
        self._status = status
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
        if self._lamp_locked or self._status != "checking":
            return
        self._paint_dot(connecting_lamp(time.monotonic()), remember=False)

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                item = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if not item or self._lamp_locked:
                continue
            if item[0] == "conn":
                self._set_conn_light(item[1], item[3] if len(item) > 3 else None)

    def _show_branches(self, names: list[str]) -> None:
        """Replace the dropdown directly (previews). A selection no longer listed is cleared."""
        tag = self._tag("branch")
        if not dpg.does_item_exist(tag):
            return
        selected = str(dpg.get_value(tag) or "").strip()
        if selected not in names:
            selected = ""
        dpg.configure_item(tag, items=list(names))
        dpg.set_value(tag, selected)

    def shutdown(self) -> None:
        if self._url_handlers is not None and dpg.does_item_exist(self._url_handlers):
            dpg.delete_item(self._url_handlers)
        self._url_handlers = None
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
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    # Capture (graph save, module save) takes the field's text as it is now,
    # even when no Enter or focus loss has applied it yet. The runner hears it
    # as set_gh_url; its published parameters lag, so the field wins here.
    node._on_url_left()
    values = dict(node.hosted.parameters())
    tag = node._tag("git_url")
    if dpg.does_item_exist(tag):
        values[PARAM_GIT_URL] = str(dpg.get_value(tag) or "").strip()
    return values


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
        # Stop the model (no GitHub calls) and lock the lamp first so a late
        # render or paint cannot replace the fixture.
        node._lamp_locked = True
        node.hosted.close()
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

    return {
        "parameters": {PARAM_GIT_URL: url, PARAM_BRANCH: branch},
        "feed": feed,
    }
