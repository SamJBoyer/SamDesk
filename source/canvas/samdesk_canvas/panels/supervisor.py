"""Supervisor operator panel — the engine's right slot (not a Catalog node).

Selecting a node on the board (``CANVAS:SELECTED``) opens its log in the Logs tab.
The graphs tab lists the running graphs and their runners
(:class:`samdesk_canvas.panels.runners.RunnersView`, #505).

The Supervisor itself runs inside the Engine process
(``samdesk_engine.supervisor``); this panel talks to it over Redis like any
other client. "start be" asks the Engine to (re)start it
(``Engine.ensure_supervisor``), for example after another Engine that held the
lock has closed.

The once-a-second status poll, "start be", and "send" run on ``offload``
workers, so a slow or hung Redis, or a Supervisor start (Redis connect, key
sweep, back-end discovery, joining a lost generation's threads), never stalls
the frame. "send" launches after the start finishes, from the same worker. An explicit refresh (``force``) is
still synchronous, bounded by the ``redis_connect`` timeouts.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import (
    SupervisorClient,
    discover_backends,
    offload,
)
from samdesk_contracts.chrome import MUTED, STATUS_FAIL, STATUS_OFF, STATUS_OK
from samdesk_contracts.log_session import session_log_path
from samdesk_ui.panel import RIGHT, Panel
from samdesk_contracts.pubsub import CANVAS_GRAPH, CANVAS_SELECTED, Fields

from samdesk_canvas.panels.runners import RunnersView

COLOR_DIM = MUTED

SUPERVISOR_PANEL_TAG = "supervisor_panel_window"
SUPERVISOR_BODY_TAG = f"{SUPERVISOR_PANEL_TAG}::body"
SUPERVISOR_TOGGLE_TAG = f"{SUPERVISOR_PANEL_TAG}::toggle"
SUPERVISOR_TITLE = "supervisor"
SUPERVISOR_WIDTH = 300
_STATUS_POLL_S = 1.0
# Newest lines only. A kept line is shown in full (wrapped to the pane); the
# cut is by line count so a trailing error is not dropped for older lines.
_PROCESS_LOG_TAIL = 200
# Bytes read from the end of a log for that tail. Session logs are not rotated,
# so reading the whole file once a second grew with uptime.
_TAIL_BYTES = 64 * 1024
# Nodes-tab action strip. Distinct from the Logs-tab process tail above;
# both keep the newest 200 lines.
_EVENT_STRIP_LINES = 200
# Child padding plus a vertical scrollbar. Wrapped lines stay inside the pane
# instead of running off the right edge.
_LOG_WRAP_INSET = 36
_LIVE: dict[str, "SupervisorPanel"] = {}


class SupervisorPanel(Panel):
    panel_id = "supervisor"
    slot = RIGHT
    tag = SUPERVISOR_PANEL_TAG
    title = SUPERVISOR_TITLE
    size = SUPERVISOR_WIDTH
    collapsible = True

    def __init__(self) -> None:
        super().__init__()
        self._client: Optional[SupervisorClient] = None
        self._root_tag = "supervisor_panel"
        self._redis_ok = False
        self._backend_ok = False
        self._last_poll = 0.0
        self._polling = False
        self._starting_backend = False
        self._status = ""
        self._log_lines: list[str] = []
        self._backends: list[str] = []
        self._selected_catalog: Optional[str] = None
        self._running: list[dict[str, str]] = []
        self._running_labels: list[str] = []
        self._selected_running_uid: Optional[str] = None
        self._log_endpoint: Optional[str] = None
        # Frames left to re-assert the Logs tab. ImGui applies a tab selection
        # one render late and the tab bar reports the old tab meanwhile, so the
        # request must survive into the frame after it was made.
        self._pending_logs_tab = 0
        # Frames left to sit the child on the newest kept line. Wrap changes
        # the text height one render late, so the first set_y_scroll can miss.
        self._pending_log_stick = 0
        self.runners = RunnersView(publish=self.publish)

    @property
    def client(self) -> SupervisorClient:
        if self._client is None:
            self._client = SupervisorClient()
        return self._client

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def _append_log(self, text: str) -> None:
        self._log_lines.append(text)
        self._log_lines = self._log_lines[-_EVENT_STRIP_LINES:]
        tag = self._tag("log")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, "\n".join(self._log_lines))

    def _process_log_wrap(self) -> int:
        """Pixel width at which a log line wraps, once the pane has a size."""
        host = self._tag("log_host")
        width = 0
        if dpg.does_item_exist(host):
            try:
                width = int(dpg.get_item_rect_size(host)[0])
            except Exception:
                width = 0
        if width < 80:
            width = SUPERVISOR_WIDTH
        return max(80, width - _LOG_WRAP_INSET)

    def _sync_process_log_wrap(self) -> None:
        tag = self._tag("process_log")
        if not dpg.does_item_exist(tag):
            return
        wrap = self._process_log_wrap()
        try:
            current = int(dpg.get_item_configuration(tag).get("wrap") or 0)
        except Exception:
            current = 0
        if current != wrap:
            dpg.configure_item(tag, wrap=wrap)
            # Reflow changes the text height. Stay on the newest line.
            self._pending_log_stick = max(self._pending_log_stick, 2)

    def _stick_process_log(self) -> None:
        """Sit on the newest kept line once wrap has given the text a height."""
        host = self._tag("log_host")
        if not dpg.does_item_exist(host):
            return
        try:
            bottom = float(dpg.get_y_scroll_max(host) or 0)
        except Exception:
            return
        if bottom <= 0:
            return
        try:
            dpg.set_y_scroll(host, bottom)
        except Exception:
            return

    def _set_process_log(self, text: str) -> None:
        tag = self._tag("process_log")
        if not dpg.does_item_exist(tag):
            return
        # A poll that writes the same tail used to reset the child to the top,
        # so the newest error (the reason this pane exists) jumped out of view.
        if str(dpg.get_value(tag) or "") == text:
            self._sync_process_log_wrap()
            return
        dpg.set_value(tag, text)
        self._sync_process_log_wrap()
        self._pending_log_stick = 2

    def _dot_color(self, ok: bool) -> tuple[int, int, int, int]:
        return STATUS_OK if ok else STATUS_FAIL

    def _refresh_status_widgets(self) -> None:
        if dpg.does_item_exist(self._tag("redis_dot")):
            dpg.configure_item(
                self._tag("redis_dot"), color=self._dot_color(self._redis_ok)
            )
        if dpg.does_item_exist(self._tag("backend_dot")):
            dpg.configure_item(
                self._tag("backend_dot"), color=self._dot_color(self._backend_ok)
            )
        if dpg.does_item_exist(self._tag("status_lbl")):
            dpg.set_value(self._tag("status_lbl"), self._status)

    @staticmethod
    def _running_label(entry: dict[str, str]) -> str:
        endpoint = entry.get("node_endpoint") or "?"
        uid = entry.get("unique_id") or "?"
        pid = entry.get("PID") or "?"
        short = uid if len(uid) <= 8 else uid[:8]
        hb_pid = (entry.get("node_pid") or "").strip()
        if hb_pid and hb_pid != pid:
            return f"{endpoint}  {short}…  pid={hb_pid}"
        return f"{endpoint}  {short}…  pid={pid}"

    @staticmethod
    def _tail_file(path: str, max_lines: int = _PROCESS_LOG_TAIL) -> str:
        if not path:
            return "(no log_path)"
        try:
            p = Path(path)
            if not p.is_file():
                return f"(log file missing: {path})"
            with p.open("rb") as handle:
                handle.seek(0, 2)
                size = handle.tell()
                start = max(0, size - _TAIL_BYTES)
                handle.seek(start)
                raw = handle.read()
            text = raw.decode("utf-8", errors="replace")
        except Exception as exc:
            return f"(failed to read log: {exc})"
        lines = text.splitlines()
        if start > 0 and lines:
            # The first line was cut mid-way by the seek.
            lines = lines[1:]
        if len(lines) > max_lines:
            lines = lines[-max_lines:]
        return "\n".join(lines) if lines else "(empty log)"

    def _session_log_text(self, endpoint: str) -> str:
        try:
            path = str(session_log_path(endpoint))
        except Exception as exc:
            return f"(no log for {endpoint}: {exc})"
        text = self._tail_file(path)
        # ``_tail_file`` embeds the filesystem path in its error strings. The
        # Logs tab must not show that path when the session file is missing.
        if (
            text.startswith("(log file missing")
            or text.startswith("(failed to read log")
            or text == "(no log_path)"
        ):
            return "(no log)"
        return text

    def _running_by_uid(self, uid: str) -> Optional[dict[str, str]]:
        for entry in self._running:
            if entry.get("unique_id") == uid:
                return entry
        return None

    def _show_entry_log(self, entry: dict[str, str]) -> None:
        path = (entry.get("log_path") or "").strip()
        # A stale RUNNINGNODES path (session rotated, file not created yet)
        # should not hide the session log, and should not print that path.
        # The file's presence decides that, so a real log that starts with
        # the missing-file wording is still shown. A failed read falls
        # through so its exception text, which includes the path, is not.
        if path and Path(path).is_file():
            text = self._tail_file(path)
            if not text.startswith("(failed to read log"):
                self._set_process_log(text)
                return
        endpoint = (entry.get("node_endpoint") or "").strip() or (
            self._log_endpoint or ""
        )
        if endpoint:
            self._set_process_log(self._session_log_text(endpoint))
            return
        self._set_process_log("(no log_path)")

    def _refresh_process_log(self) -> None:
        # The running listbox highlights its first row without a click. That
        # default is not a selection: it must not cover the open log, and Stop
        # must not treat it as the process to kill.
        entry = None
        if self._selected_running_uid:
            entry = self._running_by_uid(self._selected_running_uid)
        if entry is not None:
            self._show_entry_log(entry)
            return
        if self._log_endpoint:
            self._set_process_log(self._session_log_text(self._log_endpoint))
            return
        self._set_process_log("Select a running node to view its log.")

    def _restore_running_selection(self) -> None:
        tag = self._tag("running")
        if not dpg.does_item_exist(tag) or not self._selected_running_uid:
            return
        for entry, label in zip(self._running, self._running_labels):
            if entry.get("unique_id") == self._selected_running_uid:
                dpg.set_value(tag, label)
                return

    def _refresh_lists(self) -> None:
        catalog = self._tag("catalog")
        if dpg.does_item_exist(catalog):
            dpg.configure_item(
                catalog, items=self._backends or ["(no BE nodes discovered)"]
            )
        running = self._tag("running")
        if dpg.does_item_exist(running):
            self._running_labels = [self._running_label(e) for e in self._running]
            dpg.configure_item(
                running,
                items=self._running_labels or ["(none running)"],
            )
            self._restore_running_selection()
        self._refresh_process_log()

    def _fetch_status(self, rescan: bool) -> dict:
        """Read Redis (and, on rescan, the node tree). Safe off the frame thread."""
        try:
            redis_ok = self.client.redis_ok()
            backend_ok = self.client.backend_ok() if redis_ok else False
            # Rescan only on an explicit action. The status tick used to call
            # discover_backends(), which walks the bind-mounted node tree, and
            # that stall blocked wheel zoom.
            backends = sorted(discover_backends()) if rescan else None
            running = self.client.list_running() if redis_ok else []
            return {
                "redis_ok": redis_ok,
                "backend_ok": backend_ok,
                "backends": backends,
                "running": running,
                "status": f"running={len(running)}",
            }
        except Exception as exc:  # noqa: BLE001 — UI must stay up if Redis is down
            return {
                "redis_ok": False,
                "backend_ok": False,
                "backends": None,
                "running": [],
                "status": f"status error: {exc}",
            }

    def _apply_status(self, result: dict) -> None:
        self._redis_ok = bool(result["redis_ok"])
        self._backend_ok = bool(result["backend_ok"])
        if result["backends"] is not None:
            self._backends = result["backends"]
        self._running = list(result["running"])
        self._status = str(result["status"])
        self._refresh_status_widgets()
        self._refresh_lists()

    def _apply_polled(self, result: dict) -> None:
        self._polling = False
        if self._root_tag in _LIVE:
            self._apply_status(result)

    def _poll_failed(self, _exc: BaseException) -> None:
        self._polling = False

    def _poll_status(self, force: bool = False) -> None:
        """Refresh status. ``force`` reads now (explicit actions, tests); the
        timed tick reads on a worker and applies the result on a later frame."""
        now = time.monotonic()
        if force:
            self._last_poll = now
            self._apply_status(self._fetch_status(rescan=True))
            return
        if self._polling or (now - self._last_poll) < _STATUS_POLL_S:
            return
        self._last_poll = now
        self._polling = True
        offload.submit(
            lambda: self._fetch_status(rescan=False),
            on_done=self._apply_polled,
            on_error=self._poll_failed,
            name="supervisor-status",
        )

    def _start_backend_async(self) -> None:
        """The start-be button. Taking the lock talks to Redis, so it runs on a worker."""
        self._ensure_backend_async(None)

    def _ensure_backend_async(self, then: Optional[Callable[[], object]]) -> bool:
        """Make sure a Supervisor runs, on an ``offload`` worker, then (still on
        the worker) run ``then`` when it does. The outcome is reported on the
        frame thread. Returns False when a start is already in flight."""
        if self._starting_backend:
            return False
        self._starting_backend = True

        def work() -> tuple[bool, bool, object, dict]:
            started = False
            ok = self.client.backend_ok()
            if not ok:
                started = True
                ok = self._start_engine_supervisor()
            result = then() if (ok and then is not None) else None
            # The refresh (Redis reads and a node-tree rescan) also stays here.
            return ok, started, result, self._fetch_status(rescan=True)

        def done(outcome: tuple[bool, bool, object, dict]) -> None:
            self._starting_backend = False
            ok, started, result, status = outcome
            if self._root_tag in _LIVE:
                self._last_poll = time.monotonic()
                self._apply_status(status)
            if then is None or started:
                self._report_backend(ok)
            if then is None:
                return
            if not ok:
                self._append_log("Send: backend not running")
                return
            self._append_log(str(result))

        def failed(exc: BaseException) -> None:
            self._starting_backend = False
            self._append_log(f"Backend failed to start — {exc}")

        self._append_log(
            "Starting supervisor backend…" if then is None else "Send: checking the backend…"
        )
        offload.submit(work, on_done=done, on_error=failed, name="start-supervisor")
        return True

    def _report_backend(self, ok: bool) -> None:
        """Log the start outcome. The caller has already refreshed status."""
        if ok:
            self._append_log("Backend running")
            return
        try:
            hint = str(session_log_path("supervisor"))
        except Exception:
            hint = "output/logs/CURRENT → supervisor.md"
        self._append_log(f"Backend failed to start — see {hint}")

    def _start_engine_supervisor(self) -> bool:
        """``Engine.ensure_supervisor`` on the host, when it has one."""
        ensure = getattr(self.host, "ensure_supervisor", None)
        if ensure is None:
            return False
        return bool(ensure())

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = 520,
        height: int = 520,
    ) -> None:
        """Fill a parent with Supervisor widgets."""
        self._root_tag = tag_prefix
        _ = width, height

        with dpg.tab_bar(parent=parent, tag=self._tag("tabs")):
            with dpg.tab(label="nodes", tag=self._tag("tab_nodes")):
                with dpg.group(horizontal=True):
                    dpg.add_text("redis:")
                    dpg.add_text("*", tag=self._tag("redis_dot"), color=STATUS_OFF)
                    dpg.add_spacer(width=10)
                    dpg.add_text("backend:")
                    dpg.add_text("*", tag=self._tag("backend_dot"), color=STATUS_OFF)
                    dpg.add_spacer(width=8)
                    dpg.add_text("", tag=self._tag("status_lbl"), wrap=180)

                with dpg.group(horizontal=True):
                    dpg.add_button(label="send", width=70, callback=self._on_send)
                    dpg.add_button(label="stop", width=70, callback=self._on_stop)
                    dpg.add_button(label="stop all", width=70, callback=self._on_stop_all)

                with dpg.group(horizontal=True):
                    dpg.add_button(
                        label="refresh",
                        width=70,
                        callback=lambda: self._poll_status(force=True),
                    )
                    dpg.add_button(
                        label="start be",
                        width=70,
                        callback=lambda: self._start_backend_async(),
                    )

                dpg.add_separator()
                dpg.add_text("catalog", color=COLOR_DIM)
                dpg.add_listbox(
                    items=["(loading…)"],
                    tag=self._tag("catalog"),
                    num_items=2,
                    width=-1,
                    callback=self._on_catalog_select,
                )

                dpg.add_separator()
                dpg.add_text("running", color=COLOR_DIM)
                dpg.add_listbox(
                    items=["(none running)"],
                    tag=self._tag("running"),
                    num_items=2,
                    width=-1,
                    callback=self._on_running_select,
                )

                dpg.add_separator()
                dpg.add_text("actions", color=COLOR_DIM)
                dpg.add_input_text(
                    tag=self._tag("log"),
                    default_value="",
                    multiline=True,
                    readonly=True,
                    width=-1,
                    height=-1,
                )

            with dpg.tab(label="graphs", tag=self._tag("tab_graphs")):
                self.runners.build(
                    self._tag("tab_graphs"),
                    tag_prefix=self._tag("graphs"),
                    wrap=self._process_log_wrap(),
                )

            with dpg.tab(label="logs", tag=self._tag("tab_logs")):
                # A multiline input does not wrap, so a 300px pane showed only
                # the timestamp and the start of the logger name. Wrapped text
                # keeps the message, including errors, on the following lines.
                with dpg.child_window(
                    tag=self._tag("log_host"),
                    width=-1,
                    height=-1,
                    border=False,
                    horizontal_scrollbar=False,
                ):
                    dpg.add_text(
                        "Select a running node to view its log.",
                        tag=self._tag("process_log"),
                        wrap=self._process_log_wrap(),
                    )

        self._poll_status(force=True)
        _LIVE[tag_prefix] = self

    # --- Panel hooks ---

    def build(self, parent: str) -> None:
        self.build_ui(parent, tag_prefix=self.tag)
        self.subscribe(CANVAS_SELECTED, self._on_canvas_selected)
        self.subscribe(CANVAS_GRAPH, self._on_canvas_graph)

    def ready(self) -> None:
        # The boot graph (graphs/CURRENT) is the viewed graph until the human
        # chooses another; CANVAS:GRAPH reports every later change.
        canvas = self.host.panel("canvas") if self.host is not None else None
        viewed = getattr(canvas, "viewed_graph", None)
        if callable(viewed):
            self.runners.set_viewed_path(viewed())

    def _on_canvas_graph(self, fields: Fields) -> None:
        self.runners.set_viewed_path(fields.get("path") or "")

    def on_frame(self, dt: float) -> None:
        self._on_frame()

    def _on_frame(self) -> None:
        if not dpg.does_item_exist(SUPERVISOR_PANEL_TAG) and not dpg.does_item_exist(
            self._root_tag
        ):
            return
        self._poll_status()
        self.runners.on_frame()
        self._sync_process_log_wrap()
        if self._pending_logs_tab > 0:
            self._apply_logs_tab()
            self._pending_logs_tab -= 1
        if self._pending_log_stick > 0:
            self._stick_process_log()
            self._pending_log_stick -= 1

    def on_resize(self, width: int, height: int) -> None:
        self._sync_process_log_wrap()
        self.runners.set_wrap(self._process_log_wrap())

    def shutdown(self) -> None:
        self.runners.shutdown()
        _LIVE.pop(self._root_tag, None)

    def _on_canvas_selected(self, fields: Fields) -> None:
        backends = tuple(
            ep for ep in str(fields.get("backends") or "").split(",") if ep
        )
        self.show_logs_for_node(str(fields.get("name") or ""), backends, focus=True)

    def _apply_logs_tab(self) -> None:
        tabs = self._tag("tabs")
        logs = self._tag("tab_logs")
        if dpg.does_item_exist(tabs) and dpg.does_item_exist(logs):
            dpg.set_value(tabs, logs)

    def _focus_logs_tab(self) -> None:
        self._pending_logs_tab = 2
        self._apply_logs_tab()

    def show_logs_for_node(
        self,
        name: str,
        backends: tuple[str, ...] = (),
        *,
        focus: bool = True,
    ) -> None:
        """Show the session / RUNNINGNODES log for a canvas node."""
        endpoints: list[str] = []
        for item in backends:
            if item and item not in endpoints:
                endpoints.append(item)
        if name and name not in endpoints:
            endpoints.append(name)

        entry = None
        for endpoint in endpoints:
            for running in self._running:
                if running.get("node_endpoint") == endpoint:
                    entry = running
                    break
            if entry is not None:
                break

        if entry is not None:
            self._selected_running_uid = entry.get("unique_id")
            # Keep the endpoint. When this process leaves the running list the
            # canvas node is still selected, and the session log has to stay.
            endpoint = (entry.get("node_endpoint") or "").strip()
            self._log_endpoint = endpoint or (endpoints[0] if endpoints else name) or None
            self._restore_running_selection()
            self._refresh_process_log()
        else:
            self._selected_running_uid = None
            self._log_endpoint = endpoints[0] if endpoints else name
            self._refresh_process_log()
        if focus:
            self._focus_logs_tab()

    def _on_catalog_select(self, sender, app_data, user_data=None) -> None:
        name = str(app_data if app_data is not None else "").strip()
        if name and name in self._backends:
            self._selected_catalog = name
        else:
            self._selected_catalog = None

    def _on_running_select(self, sender, app_data, user_data=None) -> None:
        label = str(app_data if app_data is not None else "").strip()
        for entry, entry_label in zip(self._running, self._running_labels):
            if entry_label == label:
                self._selected_running_uid = entry.get("unique_id")
                self._log_endpoint = (entry.get("node_endpoint") or "").strip() or None
                self._refresh_process_log()
                self._focus_logs_tab()
                return

    def _selected_catalog_name(self) -> Optional[str]:
        if self._selected_catalog and self._selected_catalog in self._backends:
            return self._selected_catalog
        tag = self._tag("catalog")
        if dpg.does_item_exist(tag):
            name = str(dpg.get_value(tag) or "").strip()
            if name in self._backends:
                return name
        return None

    def _selected_running_entry(self) -> Optional[dict[str, str]]:
        """The running row the operator clicked, not the listbox's default highlight."""
        uid = self._selected_running_uid
        if not uid:
            return None
        return self._running_by_uid(uid)

    def _on_send(self) -> None:
        """Launch the selected catalog BE. Starting the Supervisor (when it is
        not alive) and the LAUNCHREQUEST run on a worker; the result is logged
        on a later frame."""
        name = self._selected_catalog_name()
        if not name:
            self._append_log("Send: select a catalog BE node")
            return

        def launch() -> str:
            entry_id = self.client.launch_node(name, parameters="")
            return f"LAUNCHREQUEST {name} -> {entry_id}"

        if not self._ensure_backend_async(launch):
            self._append_log("Send: the backend is still starting; try again")

    def _on_stop(self) -> None:
        if not self.client.backend_ok():
            self._append_log("Stop: backend not running")
            return
        entry = self._selected_running_entry()
        if not entry:
            self._append_log("Stop: select a running node")
            return
        endpoint = entry.get("node_endpoint") or ""
        uid = entry.get("unique_id") or ""
        if not endpoint or not uid:
            self._append_log("Stop: incomplete RUNNINGNODES entry")
            return
        entry_id = self.client.kill_node(endpoint, uid)
        self._append_log(f"KILLREQUEST {endpoint} {uid[:8]}… -> {entry_id}")
        # Keep the clicked row. KILLREQUEST is async, and Dear PyGui does not
        # run the listbox callback when that row is already highlighted, so
        # clearing the id here makes the next Stop a no-op.
        self._poll_status(force=True)

    def _on_stop_all(self) -> None:
        self._poll_status(force=True)
        if not self._redis_ok:
            self._append_log("Stop all: Redis not connected")
            return
        n = self.client.kill_all_running()
        self._append_log(f"KILLREQUEST queued for {n} running node(s)")
        # Same as Stop: a survivor stays selected so a later Stop still
        # targets the row the operator clicked.
        self._poll_status(force=True)


def live_panel() -> Optional[SupervisorPanel]:
    panel = _LIVE.get(SUPERVISOR_PANEL_TAG)
    if panel is not None:
        return panel
    if _LIVE:
        return next(iter(_LIVE.values()))
    return None
