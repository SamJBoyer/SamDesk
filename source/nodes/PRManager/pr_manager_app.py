"""PRManager — show and open PRs GitHub marks mergeable.

A local dismiss stays while GitHub is still calculating ``mergeable``. It
drops only once that pull leaves the mergeable queue.

The mergeable list refreshes only when ``poll_remote`` is called. Callers
own the schedule; this node does not poll on a timer, at startup, or while idle.
Changing the GIT cable clears the board. A poll result is applied only for
the URL it was fetched for, so a listing still in flight for the previous
repo cannot repaint the new one. Reject closes the pull request on the repo
the row was listed for. This node does not call GitHub's merge endpoint.
"""

from __future__ import annotations

import os
import queue
import re
import subprocess
import threading
import webbrowser
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import (
    clear_fe_error,
    coerce_parameters,
    frame_pump,
    layout,
    log_fe_error,
)
from samdesk_contracts.cables import (
    add_git_pin,
    add_poll_pin,
    connected_git_url,
    current_graph,
)
from samdesk_contracts.chrome import FRAME, MUTED, STATUS_FAIL, STATUS_OK, STATUS_PENDING
from samdesk_contracts.human_gate import (
    MERGE_CHECK_SUCCESS,
    check_repo,
    list_merge_prs,
    normalize_repo_url,
    parse_github_repo,
)
from samdesk_contracts.repo import CloneError, default_scope_root, is_clone, safe_repo_name
from samdesk_contracts.zoom import scaled_size, snap_style

GIT_TIMEOUT_SEC = 300
PARAM_MAX_DEPTH = "MAX_DEPTH"
ENV_SCOPE_ROOT = "PR_SCOPE_ROOT"

ROW_H = layout.ROW_H
DEFAULT_DEPTH = 2
MAX_DEPTH_LIMIT = 20
# Name row, then action pairs stacked under it. Depth counts pull requests;
# each one occupies this many visual rows in the well.
_ACTION_PAIRS = (
    (
        ("open_pr", "open PR", "open this pull request in the browser"),
        ("pull", "pull", "clone this pull request into Scope"),
    ),
    (
        ("vscode", "vscode", "open the checkout in VS Code"),
        ("cursor", "cursor", "open the checkout in Cursor"),
    ),
    (
        ("reject", "reject", "close this pull request on GitHub"),
        ("dismiss", "dismiss", "hide this pull request on the board"),
    ),
)
TICKET_ROWS = 1 + len(_ACTION_PAIRS)
DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    2 * ROW_H
    + layout.well_height(DEFAULT_DEPTH * TICKET_ROWS)
    + 3 * layout.ITEM_SPACING[1]
)

COLOR_OK = STATUS_OK
COLOR_ERR = STATUS_FAIL
COLOR_DIM = MUTED

ELLIPSIS = "…"

_ROW_THEME = "pr_manager::row_theme"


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


def _row_theme() -> str:
    """Rows read as a list: labels start at the left, a disarmed button goes quiet."""
    if dpg.does_item_exist(_ROW_THEME):
        return _ROW_THEME
    with dpg.theme(tag=_ROW_THEME):
        with dpg.theme_component(dpg.mvButton):
            dpg.add_theme_style(dpg.mvStyleVar_ButtonTextAlign, 0.0, 0.5)
        with dpg.theme_component(dpg.mvButton, enabled_state=False):
            dpg.add_theme_style(dpg.mvStyleVar_ButtonTextAlign, 0.0, 0.5)
            dpg.add_theme_color(dpg.mvThemeCol_Text, MUTED)
            dpg.add_theme_color(dpg.mvThemeCol_Button, FRAME)
            dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, FRAME)
            dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, FRAME)
    return _ROW_THEME


# Keep live instances alive while their embed windows exist.
_LIVE: dict[str, "PRManager"] = {}


@dataclass
class MergeIssue:
    id: int
    name: str
    pr_url: str
    row_tag: str = field(default="")
    clone_path: Optional[Path] = None
    repo_url: str = ""


def _ticket_id(value: object) -> Optional[int]:
    """Pull number from LIST_TICKETS. ``None`` when it is not a positive id."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    text = str(value or "").strip().lstrip("#")
    if text.isdigit() and int(text) > 0:
        return int(text)
    return None


def _clamp_depth(value: object) -> int:
    try:
        depth = int(value)
    except (TypeError, ValueError):
        return DEFAULT_DEPTH
    return max(1, min(MAX_DEPTH_LIMIT, depth))


def short_pr_url(url: str) -> str:
    text = (url or "").strip()
    if not text:
        return ""
    if len(text) <= 48:
        return text
    return "…" + text[-47:]


# GitHub appends this to a 403. The request id is different on every call.
_GITHUB_SUPPORT = re.compile(
    r"\s*If you reach out to GitHub Support for help, please include the request ID \S+"
    r"(?: and (?:the )?timestamp [^.]*)?\.?",
    re.IGNORECASE,
)
_GITHUB_USER_ID = re.compile(r"\s+for user ID \d+", re.IGNORECASE)


def _calm_status(text: str) -> str:
    """A status line that stays on the node and stays the same across polls.

    A rate-limit 403 names the user and a fresh request id. Painting that
    sentence runs it off the row, and logging it makes ``log_fe_error`` treat
    one outage as a new failure every poll.
    """
    raw = str(text or "")
    collapsed = " ".join(raw.split())
    if "rate limit" in collapsed.lower():
        return "Rate limit exceeded"
    if "request ID" not in collapsed and "for user ID" not in collapsed:
        return raw
    cleaned = _GITHUB_USER_ID.sub("", collapsed)
    cleaned = _GITHUB_SUPPORT.sub("", cleaned).strip()
    return cleaned or collapsed


def close_pr(owner: str, repo: str, number: int) -> tuple[bool, str]:
    """Close an open pull request. ``(ok, message)``; never raises.

    Uses ``github_request`` (``PATCH /repos/{owner}/{repo}/pulls/{n}``).
    This is a close, not a merge.
    """
    from samdesk_contracts import human_gate

    try:
        n = int(number)
        ok, _payload, err = human_gate.github_request(
            "PATCH",
            f"/repos/{owner}/{repo}/pulls/{n}",
            body={"state": "closed"},
        )
    except Exception as exc:  # noqa: BLE001 — callers are told this never raises
        return False, str(exc) or "Failed to close pull request"
    if not ok:
        return False, err or "Failed to close pull request"
    return True, f"Rejected PR #{n}"


def open_pr_url(url: str, *, instance: str | None = None) -> tuple[bool, str]:
    text = (url or "").strip()
    if not text:
        return False, "No PR URL"
    try:
        opened = webbrowser.open(text)
    except Exception as exc:  # noqa: BLE001
        log_fe_error(
            "pr_manager",
            str(exc) or "Could not open PR",
            exc,
            instance=instance,
        )
        return False, str(exc)
    if not opened:
        return False, f"Could not open {short_pr_url(text)}"
    return True, f"Opened {short_pr_url(text)}"


def pr_number_from_url(url: str) -> Optional[int]:
    match = re.search(r"/pull/(\d+)(?:/|$)", (url or "").strip())
    return int(match.group(1)) if match else None


def scope_root() -> Path:
    """Where PR checkouts land.

    ``PR_SCOPE_ROOT`` wins. Otherwise this is the shared Scope directory
    (``SCOPE_ROOT``, else ``./Scope``).
    """
    configured = (os.environ.get(ENV_SCOPE_ROOT) or "").strip()
    if configured:
        return Path(configured)
    return default_scope_root()


def pr_checkout_path(
    repo: str, pr_number: int, root: Optional[Path] = None
) -> Path:
    return (root if root is not None else scope_root()) / safe_repo_name(repo) / f"pr-{int(pr_number)}"


def _git(args: list[str], *, cwd: Optional[Path] = None) -> str:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SEC,
            check=False,
            env=env,
        )
    except FileNotFoundError as exc:
        raise CloneError("git not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise CloneError(f"git {' '.join(args)} timed out") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise CloneError(f"git {' '.join(args)} failed: {detail}")
    return result.stdout


def pull_pr(
    *,
    url: str,
    repo: str,
    pr_number: int,
    root: Optional[Path] = None,
) -> Path:
    """Clone ``url`` into Scope and check out ``refs/pull/<n>/head``.

    Idempotent: an existing checkout is fetched and hard-reset onto the PR head.
    """
    dest = pr_checkout_path(repo, pr_number, root)
    clone_url = (url or "").strip()
    if not clone_url:
        raise ValueError("pull_pr requires a repository URL")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not is_clone(dest):
        if dest.exists() and any(dest.iterdir()):
            raise ValueError(
                f"{dest} already exists and is not a git clone; refusing to overwrite it"
            )
        _git(["clone", clone_url, str(dest)])

    ref = f"pr-{int(pr_number)}"
    _git(
        ["fetch", "origin", f"+refs/pull/{int(pr_number)}/head"],
        cwd=dest,
    )
    _git(["checkout", "--force", "-B", ref, "FETCH_HEAD"], cwd=dest)
    _git(["clean", "-fd"], cwd=dest)
    return dest


def open_in_editor(editor: str, path: Path) -> tuple[bool, str]:
    """Open a folder in VS Code or Cursor IDE (not the agents window)."""
    if not path.is_dir():
        return False, f"Path does not exist: {path}"

    commands = {
        "vscode": ["code", str(path)],
        "cursor": ["cursor", str(path)],
    }
    cmd = commands.get(editor)
    if not cmd:
        return False, f"Unknown editor: {editor}"

    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            shell=os.name == "nt",
        )
    except FileNotFoundError:
        return False, f"{cmd[0]} CLI not found on PATH"
    except OSError as exc:
        return False, str(exc)
    return True, f"Opened {path} in {editor}"


class PRManager:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        self._ui_queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._wake = threading.Event()
        # How many poll inputs are waiting for a refresh. The worker coalesces
        # them into one fetch; nothing increments this except poll_remote.
        self._polls = 0
        self._poll_thread: Optional[threading.Thread] = None
        self._url_lock = threading.Lock()
        # The worker reads rows while the UI thread replaces them.
        self._items_lock = threading.Lock()
        values = coerce_parameters(parameters)
        # Repo URL comes only from the GIT sink, copied in on each frame.
        self._current_repo_url = ""
        self._max_depth = _clamp_depth(values.get(PARAM_MAX_DEPTH, "") or DEFAULT_DEPTH)
        self._items: dict[int, MergeIssue] = {}
        self._dismissed: set[int] = set()
        self._rejected: set[int] = set()
        self._jobs: queue.Queue[tuple[int, Optional[str]]] = queue.Queue()
        self._reject_jobs: queue.Queue[tuple[int, str]] = queue.Queue()
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._row_layouts: dict[int, layout.LayoutScope] = {}
        self._zoom = 1.0
        self._failed: set[int] = set()
        self._frame_registered = False

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def _set_status(self, text: str, color: tuple[int, int, int, int] = COLOR_DIM) -> None:
        shown = _calm_status(text)
        tag = self._tag("status_text")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, shown)
            dpg.configure_item(tag, color=color)
        if color == COLOR_ERR:
            log_fe_error("pr_manager", shown, instance=self._root_tag)
        elif color == COLOR_OK:
            clear_fe_error("pr_manager", instance=self._root_tag)

    def _set_conn_light(self, color: tuple[int, int, int, int]) -> None:
        tag = self._tag("conn_light")
        if dpg.does_item_exist(tag):
            dpg.configure_item(tag, fill=color, color=color)

    def _sync_url_from_connection(self) -> None:
        url = connected_git_url(self._root_tag) or ""
        with self._url_lock:
            previous = self._current_repo_url
            self._current_repo_url = url
        if previous == url:
            return
        # First attach only records the URL. Cabling git does not fetch, and
        # the board stays Idle until a poll. Moving or dropping the cable
        # clears rows that belonged to the previous URL.
        if not previous:
            return
        self._clear_board()

    def _copy_item(self, issue_id: int) -> Optional[MergeIssue]:
        """A snapshot the worker can use without holding the UI lock."""
        with self._items_lock:
            item = self._items.get(issue_id)
            return None if item is None else replace(item)

    def _clear_board(self) -> None:
        with self._items_lock:
            dropped = list(self._items.items())
            self._items.clear()
        for rid, item in dropped:
            self._forget_row(rid, item.row_tag)
        self._dismissed.clear()
        self._rejected.clear()
        self._apply_layout()
        if self._current_repo_url:
            self._set_status("Idle", COLOR_DIM)
        else:
            self._set_status("No Git connection", COLOR_DIM)

    def _accepts_repo(self, fetched_for: object) -> bool:
        """Poll messages carry the URL they were fetched for. Fixtures omit it."""
        if fetched_for is None:
            return True
        return str(fetched_for) == self._current_repo_url

    def list_tickets(self) -> list[dict[str, str]]:
        """Mergeable pulls on the board. ``id`` is the pull number."""
        with self._items_lock:
            items = list(self._items.values())
        return [
            {
                "id": str(item.id),
                "title": item.name,
                "pr_url": item.pr_url,
                "repo_url": item.repo_url,
                "pulled": "1" if item.clone_path else "",
            }
            for item in items
        ]

    def open_pr(self, ticket_id: object) -> bool:
        """OPEN_PR. Open this pull request in the browser."""
        issue_id = _ticket_id(ticket_id)
        if issue_id is None:
            return False
        return self._on_open_pr("", None, issue_id)

    def pull(self, ticket_id: object) -> bool:
        """PULL. Clone this pull request into Scope."""
        issue_id = _ticket_id(ticket_id)
        if issue_id is None:
            return False
        return self._on_pull("", None, issue_id)

    def vscode(self, ticket_id: object) -> bool:
        """VSCODE. Open the checkout in VS Code, pulling first when needed."""
        issue_id = _ticket_id(ticket_id)
        if issue_id is None:
            return False
        return self._on_vscode("", None, issue_id)

    def cursor(self, ticket_id: object) -> bool:
        """CURSOR. Open the checkout in Cursor, pulling first when needed."""
        issue_id = _ticket_id(ticket_id)
        if issue_id is None:
            return False
        return self._on_cursor("", None, issue_id)

    def reject(self, ticket_id: object) -> bool:
        """REJECT. Close this pull request on GitHub."""
        issue_id = _ticket_id(ticket_id)
        if issue_id is None:
            return False
        return self._on_reject("", None, issue_id)

    def dismiss(self, ticket_id: object) -> bool:
        """DISMISS. Hide this pull request on the board."""
        issue_id = _ticket_id(ticket_id)
        if issue_id is None:
            return False
        return self._on_dismiss_row("", None, issue_id)

    def poll_remote(self) -> None:
        """Refresh mergeable PRs once from the cabled git remote.

        A POLL or WILDCARD cable calls this, and so can an orchestrator.
        Callers own the schedule: frequency, backoff, and when to run.
        This method performs one refresh request. Nothing here polls on a
        timer, and startup does not fetch.
        """
        self._sync_url_from_connection()
        with self._url_lock:
            self._polls += 1
        self._wake.set()

    def _poll_loop(self) -> None:
        """Wait for an external wake. A refresh runs only after poll input."""
        while not self._stop.is_set():
            self._wake.wait()
            if self._stop.is_set():
                return
            self._wake.clear()
            self._drain_jobs()
            with self._url_lock:
                polls = self._polls
                self._polls = 0
            if polls:
                self._fetch_once()

    def _drain_jobs(self) -> None:
        """Run queued pull and reject actions. These are clicks, not a poll."""
        while True:
            try:
                issue_id, then_open = self._jobs.get_nowait()
            except queue.Empty:
                break
            self._do_pull(issue_id, then_open=then_open)
        while True:
            try:
                reject_id, repo_url = self._reject_jobs.get_nowait()
            except queue.Empty:
                break
            self._do_reject(reject_id, repo_url)

    def _fetch_once(self) -> None:
        """One mergeable-PR refresh. Reachable only from poll input."""
        with self._url_lock:
            url = self._current_repo_url

        if not url:
            self._ui_queue.put(("conn", None, ""))
            self._ui_queue.put(("status", "No Git connection", MUTED, ""))
            return

        parsed = parse_github_repo(url)
        if not parsed:
            self._ui_queue.put(("conn", False, url))
            self._ui_queue.put(
                (
                    "status",
                    "Unsupported URL (GitHub https or SSH required)",
                    COLOR_ERR,
                    url,
                )
            )
            return

        owner, repo = parsed
        ok, issues, err, unscored = self._fetch_merge_success(owner, repo)
        if not ok:
            self._ui_queue.put(("conn", False, url))
            self._ui_queue.put(("status", err or "Connection failed", COLOR_ERR, url))
        else:
            self._ui_queue.put(("conn", True, url))
            self._ui_queue.put(
                (
                    "status",
                    f"Connected — {len(issues)} mergeable PR(s)",
                    COLOR_OK,
                    url,
                )
            )
            self._ui_queue.put(("sync", issues, unscored, url))

    def _fetch_merge_success(
        self, owner: str, repo: str
    ) -> tuple[bool, list[MergeIssue], Optional[str], list[int]]:
        ok, err = check_repo(owner, repo)
        if not ok:
            return False, [], err, []

        unscored: list[int] = []
        ok, listed, err = list_merge_prs(
            owner, repo, MERGE_CHECK_SUCCESS, unscored=unscored
        )
        if not ok:
            return False, [], err, []

        issues = [
            MergeIssue(
                id=pr.number,
                name=pr.title or f"PR #{pr.number}",
                pr_url=pr.url,
            )
            for pr in listed
        ]
        return True, issues, None, unscored

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                msg = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            kind = msg[0]
            if kind == "conn":
                fetched_for = msg[2] if len(msg) > 2 else None
                if not self._accepts_repo(fetched_for):
                    continue
                if msg[1] is None:
                    self._set_conn_light(COLOR_DIM)
                else:
                    self._set_conn_light(COLOR_OK if msg[1] else COLOR_ERR)
            elif kind == "status":
                fetched_for = msg[3] if len(msg) > 3 else None
                if not self._accepts_repo(fetched_for):
                    continue
                self._set_status(msg[1], msg[2])
            elif kind == "sync":
                pending = msg[2] if len(msg) > 2 else None
                fetched_for = msg[3] if len(msg) > 3 else None
                if not self._accepts_repo(fetched_for):
                    continue
                if isinstance(fetched_for, str) and fetched_for:
                    for issue in msg[1]:
                        issue.repo_url = fetched_for
                self._sync_rows(msg[1], pending)
            elif kind == "pulled":
                fetched_for = msg[4] if len(msg) > 4 else None
                if not self._accepts_repo(fetched_for):
                    continue
                self._on_pulled(msg[1], msg[2], msg[3])
            elif kind == "rejected":
                fetched_for = msg[3] if len(msg) > 3 else None
                if not self._accepts_repo(fetched_for):
                    continue
                self._hide_row(msg[1], f"Rejected {msg[2]}", COLOR_OK)
            elif kind == "reject_failed":
                fetched_for = msg[3] if len(msg) > 3 else None
                if not self._accepts_repo(fetched_for):
                    continue
                self._rejected.discard(msg[1])
                self._mark_row(msg[1], False)
                self._set_status(msg[2], COLOR_ERR)
            elif kind == "row":
                fetched_for = msg[3] if len(msg) > 3 else None
                if not self._accepts_repo(fetched_for):
                    continue
                self._mark_row(msg[1], bool(msg[2]))

    def _sync_rows(
        self, issues: list[MergeIssue], unscored: Optional[list[int]] = None
    ) -> None:
        live_ids = {issue.id for issue in issues}
        if unscored:
            live_ids.update(unscored)
        self._dismissed &= live_ids
        hidden = self._dismissed | self._rejected
        visible = [issue for issue in issues if issue.id not in hidden]
        seen = {issue.id for issue in visible}
        with self._items_lock:
            stale = [
                (rid, self._items.pop(rid))
                for rid in list(self._items)
                if rid not in seen
            ]
        for rid, dropped in stale:
            self._forget_row(rid, dropped.row_tag)
        for issue in visible:
            self._add_row(issue)
        self._apply_layout()

    def _row_label(self, item: MergeIssue) -> str:
        name = (item.name or "").strip()
        return name or f"PR #{item.id}"

    def _reserved_rows(self) -> int:
        """Visual rows the well reserves. One pull request is ``TICKET_ROWS``."""
        return self._max_depth * TICKET_ROWS

    def _filled_rows(self) -> int:
        return len(self._items) * TICKET_ROWS

    def _apply_layout(self) -> None:
        scroll = self._tag("issue_scroll")
        if dpg.does_item_exist(scroll):
            dpg.configure_item(
                scroll,
                width=scaled_size(layout.W_XL, self._zoom),
                height=layout.fitted_well_height(self._reserved_rows(), self._zoom),
                show=True,
            )
        self._hold_depth()

    def _hold_depth(self) -> None:
        """Fill the visual rows MAX_DEPTH reserved that no pull is using.

        A child window publishes no screen rect, so the unused part of the
        queue would not hold the node open. The filler sits under the rows.
        """
        scroll = self._tag("issue_scroll")
        pad = self._tag("depth_pad")
        if not dpg.does_item_exist(scroll):
            return
        height = _reserved_pad_height(self._filled_rows(), self._reserved_rows(), self._zoom)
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

    def _fit_row_widths(self) -> None:
        """Match each row to the well's inner width after pixel snapping."""
        name_w = layout.fitted_flex_width((layout.LAMP,), layout.W_XL, self._zoom)
        action_w = layout.fitted_flex_width((layout.W_XS,), layout.W_XL, self._zoom)
        for issue_id in list(self._items):
            name = self._tag(f"name::{issue_id}")
            if dpg.does_item_exist(name):
                dpg.configure_item(name, width=name_w)
            for pair in _ACTION_PAIRS:
                tag = self._tag(f"{pair[1][0]}::{issue_id}")
                if dpg.does_item_exist(tag):
                    dpg.configure_item(tag, width=action_w)

    def _apply_zoom(self, zoom: float) -> None:
        self._zoom = float(zoom)
        self._layout.apply_zoom(self._zoom)
        for scope in self._row_layouts.values():
            scope.apply_zoom(self._zoom)
        self._fit_row_widths()
        self._apply_layout()
        for issue in self._items.values():
            self._label_row(issue)

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def _attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            self._zoom = float(getattr(bus, "zoom", 1.0) or 1.0)
            bus.attach(
                key,
                apply_zoom=self._apply_zoom,
                zoomable=self.zoomable_items(),
            )

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def _on_depth_changed(self, sender, app_data, user_data=None) -> None:
        depth = _clamp_depth(
            app_data if app_data is not None else dpg.get_value(sender)
        )
        self._max_depth = depth
        if dpg.does_item_exist(sender):
            dpg.set_value(sender, depth)
        self._apply_layout()

    def _has_pr(self, issue: MergeIssue) -> bool:
        return bool(issue.pr_url) and pr_number_from_url(issue.pr_url) is not None

    def _repo_of(self, item: Optional[MergeIssue]) -> str:
        """Repo a row was listed for. A row with none uses the cable."""
        if item is not None and item.repo_url:
            return item.repo_url
        with self._url_lock:
            return self._current_repo_url

    def _existing_checkout(self, issue: MergeIssue) -> Optional[Path]:
        number = pr_number_from_url(issue.pr_url)
        if number is None:
            return None
        url = self._repo_of(issue)
        parsed = parse_github_repo(url)
        if not parsed:
            return None
        path = pr_checkout_path(parsed[1], number)
        return path if is_clone(path) else None

    def _set_row_enabled(self, issue: MergeIssue) -> None:
        has_pr = self._has_pr(issue)
        for suffix in ("open_pr", "pull", "vscode", "cursor", "reject"):
            tag = self._tag(f"{suffix}::{issue.id}")
            if dpg.does_item_exist(tag):
                dpg.configure_item(tag, enabled=has_pr)

    def _action_callbacks(self) -> dict:
        return {
            "open_pr": self._on_open_pr,
            "pull": self._on_pull,
            "vscode": self._on_vscode,
            "cursor": self._on_cursor,
            "reject": self._on_reject,
            "dismiss": self._on_dismiss_row,
        }

    def _ticket_row_tags(self, issue_id: int) -> tuple[str, ...]:
        tags = [self._tag(f"name_row::{issue_id}")]
        for pair in _ACTION_PAIRS:
            tags.append(self._tag(f"{pair[0][0]}_row::{issue_id}"))
        return tuple(tags)

    def _forget_row(self, issue_id: int, row_tag: str) -> None:
        for tag in self._ticket_row_tags(issue_id):
            if dpg.does_item_exist(tag):
                dpg.delete_item(tag)
        if row_tag and dpg.does_item_exist(row_tag):
            dpg.delete_item(row_tag)
        scope = self._row_layouts.pop(issue_id, None)
        if scope is not None:
            scope.release()
        self._failed.discard(issue_id)

    def _mark_row(self, issue_id: int, ok: bool) -> None:
        if ok:
            self._failed.discard(issue_id)
        else:
            self._failed.add(issue_id)
        issue = self._items.get(issue_id)
        if issue is not None:
            self._set_row_light(issue)

    def _add_tip(self, tag: str, text: str) -> None:
        with dpg.tooltip(parent=tag, tag=f"{tag}::tip"):
            dpg.add_text(text, wrap=layout.W_XL, tag=f"{tag}::tip_text")

    def _set_tip(self, tag: str, text: str) -> None:
        tip_text = f"{tag}::tip_text"
        if dpg.does_item_exist(tip_text):
            dpg.set_value(tip_text, text)

    def _row_tip(self, issue: MergeIssue) -> str:
        name = self._row_label(issue)
        url = (issue.pr_url or "").strip()
        if url:
            return f"{name}\n{url}"
        return f"{name}\nno pull request url"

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

    def _label_row(self, issue: MergeIssue) -> None:
        btn = self._tag(f"name::{issue.id}")
        if not dpg.does_item_exist(btn):
            return
        pad = (2 * layout.FRAME_PADDING[0] + 4) * float(self._zoom)
        btn_w = float(dpg.get_item_configuration(btn).get("width") or 0)
        label = self._fit(self._row_label(issue), btn, max(1.0, btn_w - pad))
        dpg.configure_item(btn, label=label)

    def _set_row_light(self, issue: MergeIssue) -> None:
        tag = self._tag(f"ticket_light::{issue.id}")
        if not dpg.does_item_exist(tag):
            return
        if issue.id in self._failed:
            color = COLOR_ERR
        elif self._has_pr(issue):
            color = COLOR_OK
        else:
            color = COLOR_DIM
        dpg.configure_item(tag, fill=color, color=color)

    def _paint_row(self, issue: MergeIssue) -> None:
        self._label_row(issue)
        self._set_tip(self._tag(f"name::{issue.id}"), self._row_tip(issue))
        self._set_row_enabled(issue)
        self._set_row_light(issue)

    def _quiet(self, tag: str) -> None:
        if dpg.does_item_exist(tag):
            dpg.bind_item_theme(tag, _row_theme())

    def _add_row(self, issue: MergeIssue) -> None:
        if issue.clone_path is None:
            issue.clone_path = self._existing_checkout(issue)
        with self._items_lock:
            previous = self._items.get(issue.id)
        if previous is not None:
            issue.row_tag = previous.row_tag
            if issue.clone_path is None:
                issue.clone_path = previous.clone_path
            with self._items_lock:
                self._items[issue.id] = issue
            self._paint_row(issue)
            return

        scroll = self._tag("issue_scroll")
        if not dpg.does_item_exist(scroll):
            return

        scope = layout.LayoutScope()
        callbacks = self._action_callbacks()
        name = self._tag(f"name::{issue.id}")
        name_row = self._tag(f"name_row::{issue.id}")
        layout.list_row(
            scroll,
            name_row,
            [
                (
                    "lamp",
                    layout.LAMP,
                    self._tag(f"ticket_light_dl::{issue.id}"),
                    {
                        "dot": self._tag(f"ticket_light::{issue.id}"),
                        "color": COLOR_DIM,
                        "tooltip": "green: ready · red: last action failed · grey: no pull request",
                    },
                ),
                ("button", layout.FLEX, name, {"label": ""}),
            ],
            scope=scope,
        )
        for pair in _ACTION_PAIRS:
            cells = []
            for index, (suffix, label, tip) in enumerate(pair):
                width = layout.W_XS if index == 0 else layout.FLEX
                cells.append(
                    (
                        "button",
                        width,
                        self._tag(f"{suffix}::{issue.id}"),
                        {
                            "label": label,
                            "callback": callbacks[suffix],
                            "user_data": issue.id,
                            "tooltip": tip,
                        },
                    )
                )
            layout.list_row(
                scroll,
                self._tag(f"{pair[0][0]}_row::{issue.id}"),
                cells,
                scope=scope,
            )
        self._add_tip(name, "")
        self._quiet(name)
        for pair in _ACTION_PAIRS:
            for suffix, _label, _tip in pair:
                self._quiet(self._tag(f"{suffix}::{issue.id}"))
        issue.row_tag = name_row
        with self._items_lock:
            self._items[issue.id] = issue
        self._row_layouts[issue.id] = scope
        if self._zoom != 1.0:
            scope.apply_zoom(self._zoom)
            self._fit_row_widths()
        self._paint_row(issue)

    def _on_open_pr(self, _sender: str, _app_data: object, issue_id: int) -> bool:
        item = self._items.get(issue_id)
        if item is None:
            return False
        ok, msg = open_pr_url(item.pr_url, instance=self._root_tag)
        self._set_status(msg, COLOR_OK if ok else COLOR_ERR)
        self._mark_row(issue_id, ok)
        return ok

    def _on_pull(self, _sender: str, _app_data: object, issue_id: int) -> bool:
        if self._items.get(issue_id) is None:
            return False
        self._set_status("Pulling PR…", STATUS_PENDING)
        self._jobs.put((issue_id, None))
        self._wake.set()
        return True

    def _on_vscode(self, _sender: str, _app_data: object, issue_id: int) -> bool:
        return self._open_or_pull(issue_id, "vscode")

    def _on_cursor(self, _sender: str, _app_data: object, issue_id: int) -> bool:
        return self._open_or_pull(issue_id, "cursor")

    def _on_reject(self, _sender: str, _app_data: object, issue_id: int) -> bool:
        item = self._items.get(issue_id)
        if item is None:
            return False
        repo_url = self._repo_of(item)
        self._rejected.add(issue_id)
        self._set_status("Rejecting PR…", STATUS_PENDING)
        self._reject_jobs.put((issue_id, repo_url))
        self._wake.set()
        return True

    def _open_or_pull(self, issue_id: int, editor: str) -> bool:
        item = self._items.get(issue_id)
        if item is None:
            return False
        if item.clone_path is not None and is_clone(item.clone_path):
            ok, msg = open_in_editor(editor, item.clone_path)
            self._set_status(msg, COLOR_OK if ok else COLOR_ERR)
            self._mark_row(issue_id, ok)
            return ok
        self._set_status(f"Pulling PR for {editor}…", STATUS_PENDING)
        self._jobs.put((issue_id, editor))
        self._wake.set()
        return True

    def _do_pull(self, issue_id: int, *, then_open: Optional[str] = None) -> None:
        item = self._copy_item(issue_id)
        if item is None:
            return
        pr_number = pr_number_from_url(item.pr_url)
        url = self._repo_of(item)
        if pr_number is None:
            self._ui_queue.put(("row", issue_id, False, url))
            self._ui_queue.put(("status", "No PR URL", COLOR_ERR, url))
            return
        parsed = parse_github_repo(url)
        if not parsed:
            self._ui_queue.put(("row", issue_id, False, url))
            self._ui_queue.put(
                (
                    "status",
                    "Unsupported URL (GitHub https or SSH required)",
                    COLOR_ERR,
                    url,
                )
            )
            return
        owner, repo = parsed
        clone_url = normalize_repo_url(url, owner, repo)
        self._ui_queue.put(("status", f"Pulling PR #{pr_number}…", STATUS_PENDING, url))
        try:
            path = pull_pr(url=clone_url, repo=repo, pr_number=pr_number)
        except (CloneError, ValueError, OSError) as exc:
            log_fe_error(
                "pr_manager", f"Pull failed: {exc}", exc, instance=self._root_tag
            )
            self._ui_queue.put(("row", issue_id, False, url))
            self._ui_queue.put(("status", f"Pull failed: {exc}", COLOR_ERR, url))
            return
        self._ui_queue.put(("pulled", issue_id, path, then_open, url))

    def _do_reject(self, issue_id: int, repo_url: str = "") -> None:
        item = self._copy_item(issue_id)
        name = item.name if item else f"PR #{issue_id}"
        if not repo_url:
            repo_url = self._repo_of(item)
        parsed = parse_github_repo(repo_url)
        if not parsed:
            self._ui_queue.put(
                (
                    "reject_failed",
                    issue_id,
                    "Unsupported URL (GitHub https or SSH required)",
                    repo_url,
                )
            )
            return
        owner, repo = parsed
        try:
            ok, msg = close_pr(owner, repo, issue_id)
        except Exception as exc:  # noqa: BLE001 — this is the node's only worker
            text = f"Reject failed: {exc}"
            log_fe_error("pr_manager", text, exc, instance=self._root_tag)
            self._ui_queue.put(("reject_failed", issue_id, text))
            return
        if not ok:
            self._ui_queue.put(("reject_failed", issue_id, msg, repo_url))
            return
        self._ui_queue.put(("rejected", issue_id, name, repo_url))

    def _on_pulled(
        self, issue_id: int, path: Path, then_open: Optional[str]
    ) -> None:
        item = self._items.get(issue_id)
        if item is not None:
            item.clone_path = path
        self._mark_row(issue_id, True)
        self._set_status(f"Pulled {path.name}", COLOR_OK)
        if then_open:
            ok, msg = open_in_editor(then_open, path)
            self._set_status(msg, COLOR_OK if ok else COLOR_ERR)
            if not ok:
                self._mark_row(issue_id, False)

    def _hide_row(
        self, issue_id: int, status: str, color: tuple[int, int, int, int]
    ) -> None:
        with self._items_lock:
            item = self._items.pop(issue_id, None)
        if item is not None:
            self._forget_row(issue_id, item.row_tag)
        self._set_status(status, color)
        self._apply_layout()

    def _on_dismiss_row(self, _sender: str, _app_data: object, issue_id: int) -> bool:
        item = self._items.get(issue_id)
        if item is None:
            return False
        self._dismissed.add(issue_id)
        self._hide_row(issue_id, f"Dismissed {item.name}", COLOR_OK)
        return issue_id not in self._items

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        """Fill the hosted node with the mergeable-PR board."""
        self._root_tag = tag_prefix
        _ = width, height

        # The poll jack shares the title row. It is the only clock: a pulse
        # calls poll_remote, and nothing fetches until that happens.
        poll_pin = add_poll_pin(
            tag_prefix,
            role="in",
            node="pr_manager",
            on_pulse=self.poll_remote,
            caption="",
        )
        git_pin = add_git_pin(tag_prefix, role="in", node="pr_manager", caption="")
        for pin in (poll_pin, git_pin):
            for spacer in dpg.get_item_children(pin, 1) or ():
                dpg.configure_item(spacer, show=False)
        self._seat_poll_pin(poll_pin)
        layout.tooltip(poll_pin, "poll the remote")

        with self._layout:
            head = dpg.add_group(parent=git_pin)
            dpg.bind_item_theme(head, layout.node_body_theme())
            with layout.row(head, self._tag("status_row")):
                layout.lamp(
                    self._tag("status_row"),
                    self._tag("conn_light_dl"),
                    self._tag("conn_light"),
                    COLOR_DIM,
                    tooltip="green: repo read · red: GitHub error · grey: no GIT cable",
                )
                layout.status_line(
                    self._tag("status_row"),
                    self._tag("status_text"),
                    "Idle",
                    tooltip="mergeable pull requests",
                )
            body = dpg.add_node_attribute(parent=parent, attribute_type=dpg.mvNode_Attr_Static)
            dpg.bind_item_theme(body, layout.node_body_theme())
            layout.list_row(
                body,
                self._tag("depth_row"),
                [
                    (
                        "int",
                        layout.W_XS,
                        self._tag("max_depth"),
                        {
                            "default_value": self._max_depth,
                            "min_value": 1,
                            "max_value": MAX_DEPTH_LIMIT,
                            "min_clamped": True,
                            "max_clamped": True,
                            "callback": self._on_depth_changed,
                            "tooltip": "pull requests shown before the list scrolls",
                        },
                    ),
                ],
            )
            gap = layout.fit_width(layout.W_XS)
            dpg.add_spacer(
                parent=self._tag("depth_row"),
                tag=self._tag("depth_gap"),
                width=gap,
                height=1,
            )
            self._layout.record(self._tag("depth_gap"), gap, 1)
            # Reserved at MAX_DEPTH pulls. Each pull is a name plus its actions.
            layout.list_well(
                body,
                self._tag("issue_scroll"),
                self._reserved_rows(),
                scope=layout.LayoutScope(),
            )
            dpg.configure_item(self._tag("issue_scroll"), no_scrollbar=True)

        self._apply_layout()
        dpg.set_item_user_data(parent, self._attach())
        self._start_services()
        _LIVE[tag_prefix] = self

    def _seat_poll_pin(self, pin: str) -> None:
        """Park the poll jack above the body so it sits under the title bar."""
        node = self._root_tag
        if not dpg.does_item_exist(node):
            return
        children = dpg.get_item_children(node, slot=1) or []
        if not children:
            return
        if dpg.does_item_exist(pin):
            dpg.move_item(pin, parent=node, before=children[0])

    def _start_services(self) -> None:
        if self._poll_thread and self._poll_thread.is_alive():
            return
        self._stop.clear()
        self._poll_thread = threading.Thread(
            target=self._poll_loop, name="pr-manager-poll", daemon=True
        )
        self._poll_thread.start()
        if not self._frame_registered:
            frame_pump.register(self._on_frame)
            self._frame_registered = True

    def _on_frame(self) -> None:
        if not dpg.does_item_exist(self._root_tag):
            return
        self._sync_url_from_connection()
        self._drain_ui_queue()

    def shutdown(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._frame_registered:
            frame_pump.unregister(self._on_frame)
            self._frame_registered = False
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
    """Module-level builder for FeSpec / SamDesk canvas hosting."""
    PRManager(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def poll_remote(tag_prefix: str) -> None:
    """POLL_REMOTE. Refresh mergeable PRs on the hosted node ``tag_prefix``.

    Callers own the schedule. PR Manager does not poll on its own: pass the
    hosted tag each time a refresh should run.
    """
    node = _LIVE.get(tag_prefix)
    if node is None:
        return
    node.poll_remote()


def list_tickets(tag_prefix: str) -> list[dict[str, str]]:
    """LIST_TICKETS. Mergeable pulls on the hosted board. Empty when nothing is hosted."""
    node = _LIVE.get(tag_prefix)
    return [] if node is None else node.list_tickets()


def open_pr(tag_prefix: str, ticket_id: object) -> bool:
    """OPEN_PR. Open the pull from LIST_TICKETS in the browser."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.open_pr(ticket_id)


def pull(tag_prefix: str, ticket_id: object) -> bool:
    """PULL. Clone the pull from LIST_TICKETS into Scope."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.pull(ticket_id)


def vscode(tag_prefix: str, ticket_id: object) -> bool:
    """VSCODE. Open the checkout in VS Code."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.vscode(ticket_id)


def cursor(tag_prefix: str, ticket_id: object) -> bool:
    """CURSOR. Open the checkout in Cursor."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.cursor(ticket_id)


def reject(tag_prefix: str, ticket_id: object) -> bool:
    """REJECT. Close the pull from LIST_TICKETS on GitHub."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.reject(ticket_id)


def dismiss(tag_prefix: str, ticket_id: object) -> bool:
    """DISMISS. Hide the pull from LIST_TICKETS on the board."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.dismiss(ticket_id)


def read_parameters(tag_prefix: str) -> dict[str, str]:
    """Current parameter values of the instance hosted under ``tag_prefix``.

    The repo URL is not a parameter; it arrives on the GIT sink.
    """
    depth_tag = f"{tag_prefix}::max_depth"
    if not dpg.does_item_exist(depth_tag):
        return {}
    return {PARAM_MAX_DEPTH: str(_clamp_depth(dpg.get_value(depth_tag)))}


_PREVIEW_ROWS = {
    "one": [MergeIssue(4, "t4-ticket", "https://github.com/acme/widgets/pull/4")],
}


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for layout checks. ``None``: state does not apply."""
    if state == "empty":
        return {}
    if state not in _PREVIEW_ROWS:
        return None
    rows = _PREVIEW_ROWS[state]

    def feed(tag_prefix: str) -> None:
        node = _LIVE.get(tag_prefix)
        if node is None:
            return
        node._stop.set()
        fresh = [MergeIssue(item.id, item.name, item.pr_url) for item in rows]
        node._ui_queue.put(("conn", True))
        node._ui_queue.put(("status", "Connected", COLOR_OK))
        node._ui_queue.put(("sync", fresh, []))

    return {"feed": feed}


def main() -> None:
    raise SystemExit(
        "PRManager FE is canvas-only. Drop it from the SamDesk Catalog."
    )


if __name__ == "__main__":
    main()
