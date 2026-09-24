"""Work Dispatcher — a human gate that hands labeled git issues to CloudFactory."""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
import redis
from megadesk_contracts import (
    coerce_parameters,
    frame_pump,
    redis_connect,
    resolve_redis_url,
)
from megadesk_contracts.chrome import (
    BUTTON,
    MUTED,
    PAPER,
    SIGNAL,
    STATUS_LIVE,
    STATUS_WARN,
)
from megadesk_contracts.human_gate import (
    LABEL_AGENT_FAILED,
    LABEL_AGENT_READY,
    check_repo,
    extract_issue_pictures,
    latest_issue_comment,
    list_labeled_issues,
    list_repo_labels,
    normalize_repo_url,
    parse_github_repo,
)
from megadesk_contracts.cables import (
    add_git_pin,
    add_poll_pin,
    add_work_pin,
    connected_git_url,
)
from megadesk_contracts.wire.work import WorkUnrouted, dispatch_to_connected_sinks

DEFAULT_LABEL = LABEL_AGENT_READY

MODEL_LEVELS = ("low", "medium", "high")
MODEL_LEVEL_IDS = {
    "low": "composer-2.5",
    "medium": "grok-4.7",
    "high": "claude-opus-5-5",
}
DEFAULT_MODEL_LEVEL = "medium"

# Graph parameters this node recognizes; declared in parameters.yaml.
PARAM_ISSUE_LABEL = "ISSUE_LABEL"
PARAM_MAX_DEPTH = "MAX_DEPTH"

COLOR_GREEN = STATUS_LIVE
COLOR_RED = STATUS_WARN
COLOR_BLUE = SIGNAL

HEADER_H = 52
TICKET_H = 36
ISSUE_W = 50
MODEL_W = 84
LABEL_W = 156
DEFAULT_DEPTH = 2
DEFAULT_WIDTH = 440
DEFAULT_HEIGHT = HEADER_H + DEFAULT_DEPTH * TICKET_H + 12
MAX_DEPTH_LIMIT = 20

# Keep live instances alive while their embed windows exist.
_LIVE: dict[str, "WorkDispatcher"] = {}


def resolve_model(value: str) -> str:
    """Map a level (low/medium/high) or a known model id onto a wire model id."""
    raw = (value or "").strip()
    lowered = raw.lower()
    if lowered in MODEL_LEVEL_IDS:
        return MODEL_LEVEL_IDS[lowered]
    ids = {item.lower(): item for item in MODEL_LEVEL_IDS.values()}
    if lowered in ids:
        return ids[lowered]
    aliases = {
        "opus-5": "claude-opus-5",
        "opus5": "claude-opus-5",
        "composer2.5": "composer-2.5",
        "composer-2.5": "composer-2.5",
    }
    if lowered in aliases:
        return aliases[lowered]
    return MODEL_LEVEL_IDS[DEFAULT_MODEL_LEVEL]


def _clamp_depth(value: object) -> int:
    try:
        depth = int(value)
    except (TypeError, ValueError):
        return DEFAULT_DEPTH
    return max(1, min(MAX_DEPTH_LIMIT, depth))


@dataclass
class IssueTicket:
    id: int
    name: str
    body: str
    url: str
    failed: bool = False
    reason: str = ""


class WorkDispatcher:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        self._ui_queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._poll_thread: Optional[threading.Thread] = None
        self._state_lock = threading.Lock()
        values = coerce_parameters(parameters)
        # Repo URL comes only from the GIT sink, copied in on each frame.
        self._current_repo_url = ""
        self._label = values.get(PARAM_ISSUE_LABEL, "").strip() or DEFAULT_LABEL
        self._max_depth = _clamp_depth(values.get(PARAM_MAX_DEPTH, "") or DEFAULT_DEPTH)
        self._labels_for = ""
        self._tickets: dict[int, IssueTicket] = {}
        self._dispatched: set[int] = set()
        self._redis: Optional[redis.Redis] = None
        self.redis_url = resolve_redis_url()
        self._root_tag = "primary"
        self._content_parent = ""
        self._frame_registered = False
        self._row_h = TICKET_H
        self._panel_w = DEFAULT_WIDTH
        self._connect_redis()

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def _connect_redis(self) -> None:
        try:
            self._redis = redis_connect(
                self.redis_url,
                socket_connect_timeout=2,
            )
            self._redis.ping()
        except (redis.RedisError, OSError, ValueError):
            self._redis = None

    def _column_height(self) -> int:
        return self._max_depth * self._row_h

    def _name_width(self) -> int:
        return max(64, self._panel_w - ISSUE_W - MODEL_W - 48)

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        """Fill the host content parent with Work Dispatcher widgets."""
        self._root_tag = tag_prefix
        self._content_parent = parent
        self._row_h = TICKET_H
        self._panel_w = max(int(width), 320)
        _ = height
        col_h = self._column_height()
        label_pad = max(8, self._panel_w - LABEL_W - 20)

        ticket_theme = self._tag("ticket_theme")
        if not dpg.does_item_exist(ticket_theme):
            with dpg.theme(tag=ticket_theme):
                with dpg.theme_component(dpg.mvButton):
                    dpg.add_theme_color(dpg.mvThemeCol_Button, BUTTON)
                    dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (44, 62, 84, 255))
                    dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (20, 140, 160, 255))
                    dpg.add_theme_color(dpg.mvThemeCol_Text, PAPER)
                    dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, 4)
                    dpg.add_theme_style(dpg.mvStyleVar_FramePadding, 6, 4)
                with dpg.theme_component(dpg.mvChildWindow):
                    dpg.add_theme_style(dpg.mvStyleVar_WindowPadding, 8, 4)
                    dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing, 8, 4)
                    dpg.add_theme_style(dpg.mvStyleVar_ChildBorderSize, 1)

        with dpg.group(parent=parent):
            with dpg.group(horizontal=True):
                dpg.add_spacer(width=label_pad, tag=self._tag("label_pad"))
                dpg.add_combo(
                    items=[self._label],
                    default_value=self._label,
                    width=LABEL_W,
                    height_mode=dpg.mvComboHeight_Small,
                    tag=self._tag("label_combo"),
                    callback=self._on_label_changed,
                )
            dpg.add_text("Idle", tag=self._tag("status_text"), color=MUTED)
            dpg.add_child_window(
                tag=self._tag("ticket_scroll"),
                width=-1,
                height=col_h,
                border=True,
            )
        dpg.bind_item_theme(self._tag("ticket_scroll"), ticket_theme)
        self._tooltip(self._tag("label_combo"), "target label")

        git_pin = add_git_pin(
            tag_prefix, role="in", node="work_dispatcher", caption=""
        )
        poll_pin = add_poll_pin(
            tag_prefix,
            role="in",
            node="work_dispatcher",
            on_pulse=self.poll_remote,
            caption="",
        )
        work_pin = add_work_pin(
            tag_prefix, role="out", node="work_dispatcher", caption=""
        )
        self._seat_top_pins(git_pin, poll_pin, work_pin)
        self._tooltip(git_pin, "git sink")
        self._tooltip(poll_pin, "poll the remote")
        self._tooltip(work_pin, "work source")

        self._apply_layout()
        dpg.set_item_user_data(parent, self.shutdown)
        self._start_services()
        _LIVE[tag_prefix] = self

    def _tooltip(self, tag: str, text: str) -> None:
        if not dpg.does_item_exist(tag):
            return
        with dpg.tooltip(tag):
            dpg.add_text(text, color=MUTED)

    def _seat_top_pins(self, *pins: str) -> None:
        """Park cable pins above the body so they sit under the title bar."""
        node = self._root_tag
        if not dpg.does_item_exist(node):
            return
        children = dpg.get_item_children(node, slot=1) or []
        if not children:
            return
        anchor = children[0]
        for pin in pins:
            if dpg.does_item_exist(pin):
                dpg.move_item(pin, parent=node, before=anchor)

    def _start_services(self) -> None:
        if self._poll_thread and self._poll_thread.is_alive():
            return
        self._stop.clear()
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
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
        if self._poll_thread:
            self._poll_thread.join(timeout=2.0)
            self._poll_thread = None
        _LIVE.pop(self._root_tag, None)

    def _sync_url_from_connection(self) -> None:
        url = connected_git_url(self._root_tag) or ""
        with self._state_lock:
            self._current_repo_url = url

    def _on_label_changed(self, sender, app_data, user_data=None) -> None:
        """Retarget the gate: a different label is a different queue of work."""
        _ = sender, user_data
        chosen = (app_data or "").strip() or DEFAULT_LABEL
        with self._state_lock:
            self._label = chosen
        self._clear_rows()
        self._ui_queue.put(("status", f"Tracking {chosen}…", STATUS_WARN))
        self.poll_remote()

    def poll_remote(self) -> None:
        """Fetch labeled issues from the cabled git remote.

        A POLL or WILDCARD cable calls this. The git URL is copied here, on
        the UI thread, and the fetch runs once. Nothing polls on a timer.
        """
        self._sync_url_from_connection()
        self._wake.set()

    def _clear_rows(self) -> None:
        for ticket_id in list(self._tickets):
            row = self._tag(f"ticket_row_{ticket_id}")
            if dpg.does_item_exist(row):
                dpg.delete_item(row)
        self._tickets.clear()

    def _remove_ticket(self, ticket_id: int) -> None:
        row = self._tag(f"ticket_row_{ticket_id}")
        if dpg.does_item_exist(row):
            dpg.delete_item(row)
        self._tickets.pop(ticket_id, None)

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait()
            if self._stop.is_set():
                return
            self._wake.clear()
            self._fetch_once()

    def _fetch_once(self) -> None:
        with self._state_lock:
            url = self._current_repo_url
            label = self._label

        if not url:
            self._ui_queue.put(("status", "No Git connection", MUTED))
            return

        parsed = parse_github_repo(url)
        if not parsed:
            self._ui_queue.put(
                (
                    "status",
                    "Unsupported URL (GitHub https or SSH required)",
                    COLOR_RED,
                )
            )
            return

        owner, repo = parsed
        repo_url = normalize_repo_url(url, owner, repo)
        ok, issues, err = self._fetch_labeled(owner, repo, label)

        if not ok:
            self._ui_queue.put(("status", err or "Connection failed", COLOR_RED))
            return

        failed = sum(1 for issue in issues if issue.failed)
        ready = len(issues) - failed
        note = f"Connected — {ready} {label} issue(s)"
        if failed:
            note = f"{note}, {failed} {LABEL_AGENT_FAILED}"
        self._ui_queue.put(("status", note, COLOR_GREEN))
        for issue in issues:
            issue.url = repo_url
        self._ui_queue.put(("sync", issues))

    def _refresh_labels(self, owner: str, repo: str) -> None:
        """Offer the repo's own labels once per repo, so the target is real."""
        slug = f"{owner}/{repo}"
        if self._labels_for == slug:
            return
        ok, labels, _err = list_repo_labels(owner, repo)
        if not ok:
            return
        self._labels_for = slug
        self._ui_queue.put(("labels", labels))

    def _fetch_labeled(
        self, owner: str, repo: str, label: str
    ) -> tuple[bool, list[IssueTicket], Optional[str]]:
        ok, err = check_repo(owner, repo)
        if not ok:
            return False, [], err

        self._refresh_labels(owner, repo)

        ok, issues, err = list_labeled_issues(owner, repo, label)
        if not ok:
            return False, [], err

        tickets = [
            IssueTicket(
                id=issue.number,
                name=issue.title,
                body=issue.body,
                url="",
                failed=label == LABEL_AGENT_FAILED,
                reason=self._failure_reason(owner, repo, issue.number)
                if label == LABEL_AGENT_FAILED
                else "",
            )
            for issue in issues
        ]
        if label != LABEL_AGENT_FAILED:
            ok, failed, _err = list_labeled_issues(owner, repo, LABEL_AGENT_FAILED)
            if ok:
                seen = {ticket.id for ticket in tickets}
                for issue in failed:
                    if issue.number in seen:
                        continue
                    tickets.append(
                        IssueTicket(
                            id=issue.number,
                            name=issue.title,
                            body=issue.body,
                            url="",
                            failed=True,
                            reason=self._failure_reason(owner, repo, issue.number),
                        )
                    )
        return True, tickets, None

    def _failure_reason(self, owner: str, repo: str, number: int) -> str:
        ok, text, _err = latest_issue_comment(owner, repo, number)
        if not ok or not text:
            return "agent failed"
        line = " ".join(text.split())
        if len(line) > 160:
            line = line[:157].rstrip() + "..."
        return line

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                msg = self._ui_queue.get_nowait()
            except queue.Empty:
                break

            kind = msg[0]
            if kind == "status":
                _, text, color = msg
                status = self._tag("status_text")
                if dpg.does_item_exist(status):
                    dpg.set_value(status, text)
                    dpg.configure_item(status, color=color)
            elif kind == "labels":
                self._set_label_items(msg[1])
            elif kind == "sync":
                self._sync_tickets(msg[1])

    def _set_label_items(self, labels: list[str]) -> None:
        tag = self._tag("label_combo")
        if not dpg.does_item_exist(tag):
            return
        items = list(labels)
        if self._label not in items:
            items.insert(0, self._label)
        dpg.configure_item(tag, items=items)
        dpg.set_value(tag, self._label)

    def _apply_layout(self) -> None:
        col_h = self._column_height()
        scroll = self._tag("ticket_scroll")
        if dpg.does_item_exist(scroll):
            dpg.configure_item(scroll, height=col_h)
        content = self._content_parent or f"{self._root_tag}::content"
        if content and dpg.does_item_exist(content):
            dpg.configure_item(content, height=HEADER_H + col_h + 10)

    def _sync_tickets(self, issues: list[IssueTicket]) -> None:
        """Replace the board with the latest labeled set; drop anything else.

        A click hides the row immediately. The factory is what changes the
        GitHub label, so until that lands the next poll would offer the same
        ticket again. Failed tickets come back: that is the retry.
        """
        visible: list[IssueTicket] = []
        for issue in issues:
            if issue.failed:
                self._dispatched.discard(issue.id)
                visible.append(issue)
                continue
            if issue.id in self._dispatched:
                continue
            visible.append(issue)
        live_ids = {issue.id for issue in visible}
        for ticket_id in list(self._tickets):
            if ticket_id not in live_ids:
                self._remove_ticket(ticket_id)
        for issue in visible:
            self._ensure_ticket_row(issue)

    def _ensure_ticket_row(self, ticket: IssueTicket) -> None:
        row_tag = self._tag(f"ticket_row_{ticket.id}")
        previous = self._tickets.get(ticket.id)
        self._tickets[ticket.id] = ticket
        if dpg.does_item_exist(row_tag):
            if (
                previous is not None
                and previous.failed == ticket.failed
                and previous.reason == ticket.reason
            ):
                return
            dpg.delete_item(row_tag)
        self._add_ticket_row(ticket, self._tag("ticket_scroll"))

    def _add_ticket_row(self, ticket: IssueTicket, parent: str) -> None:
        if not dpg.does_item_exist(parent):
            return
        row_tag = self._tag(f"ticket_row_{ticket.id}")
        inner_h = max(20, self._row_h - 14)
        name_w = max(48, self._name_width() - (18 if ticket.failed else 0))
        with dpg.child_window(
            parent=parent,
            tag=row_tag,
            width=-1,
            height=self._row_h,
            border=True,
            no_scrollbar=True,
            no_scroll_with_mouse=True,
            user_data=ticket.id,
        ):
            dpg.bind_item_theme(row_tag, self._tag("ticket_theme"))
            with dpg.group(horizontal=True):
                if ticket.failed:
                    dot_tag = self._tag(f"ticket_fail_{ticket.id}")
                    dpg.add_text("●", tag=dot_tag, color=COLOR_RED)
                    self._tooltip(dot_tag, ticket.reason or "agent failed")
                num = dpg.add_button(
                    label=f"#{ticket.id}",
                    width=ISSUE_W,
                    height=inner_h,
                    tag=self._tag(f"ticket_num_{ticket.id}"),
                    user_data=ticket.id,
                    callback=self._on_ticket_pressed,
                )
                btn = dpg.add_button(
                    label=ticket.name,
                    width=name_w,
                    height=inner_h,
                    tag=self._tag(f"ticket_btn_{ticket.id}"),
                    user_data=ticket.id,
                    callback=self._on_ticket_pressed,
                )
                dpg.bind_item_theme(num, self._tag("ticket_theme"))
                dpg.bind_item_theme(btn, self._tag("ticket_theme"))
                dpg.add_combo(
                    items=list(MODEL_LEVELS),
                    default_value=DEFAULT_MODEL_LEVEL,
                    width=MODEL_W,
                    height_mode=dpg.mvComboHeight_Small,
                    tag=self._tag(f"ticket_model_{ticket.id}"),
                )
        self._tooltip(btn, ticket.name)
        self._tooltip(self._tag(f"ticket_model_{ticket.id}"), "model")

    def _on_ticket_pressed(self, sender, app_data, user_data: int) -> None:
        _ = sender, app_data
        issue_id = user_data
        ticket = self._tickets.get(issue_id)
        if ticket is None:
            return

        with self._state_lock:
            fallback_url = self._current_repo_url
        repo_url = ticket.url or fallback_url
        parsed = parse_github_repo(repo_url)
        owner = repo = ""
        if parsed:
            owner, repo = parsed
            repo_url = normalize_repo_url(repo_url, owner, repo)

        model = resolve_model(DEFAULT_MODEL_LEVEL)
        model_tag = self._tag(f"ticket_model_{issue_id}")
        if dpg.does_item_exist(model_tag):
            model = resolve_model(dpg.get_value(model_tag) or "")

        status = self._tag("status_text")
        instructions = ticket.body or ticket.name
        pictures = extract_issue_pictures(ticket.body)
        issue = str(issue_id)
        contract = {
            "repo_url": repo_url,
            "title": ticket.name,
            "instructions": instructions,
            "model": model,
            "auto_pr": True,
            "pictures": pictures,
            "issue": issue,
        }

        if self._redis is None:
            self._connect_redis()

        if self._redis is None:
            if dpg.does_item_exist(status):
                dpg.set_value(status, "Redis unavailable — could not dispatch")
                dpg.configure_item(status, color=COLOR_RED)
            return

        try:
            order_ids = dispatch_to_connected_sinks(
                self._redis, self._root_tag, contract
            )
            self._dispatched.add(issue_id)
        except WorkUnrouted:
            if dpg.does_item_exist(status):
                dpg.set_value(status, "no WORK sink")
                dpg.configure_item(status, color=COLOR_RED)
            return
        except ValueError as exc:
            if dpg.does_item_exist(status):
                dpg.set_value(status, f"Cannot dispatch #{issue_id}: {exc}")
                dpg.configure_item(status, color=COLOR_RED)
            return
        except redis.RedisError as exc:
            if dpg.does_item_exist(status):
                dpg.set_value(status, f"Redis publish failed: {exc}")
                dpg.configure_item(status, color=COLOR_RED)
            self._redis = None
            return

        note = f"Dispatched #{issue_id} → {len(order_ids)} WORK"
        self._remove_ticket(issue_id)
        if dpg.does_item_exist(status):
            dpg.set_value(status, note)
            dpg.configure_item(status, color=COLOR_BLUE)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    """Module-level builder for FeSpec / MegaDesk graph hosting."""
    WorkDispatcher(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def poll_remote(tag_prefix: str) -> None:
    """POLL_REMOTE. Fetch labeled issues on the hosted node ``tag_prefix``."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return
    node.poll_remote()


def read_parameters(tag_prefix: str) -> dict[str, str]:
    """Current parameter values of the instance hosted under ``tag_prefix``.

    Reads the widgets rather than the instance's own fields, so what the graph
    captures is what the operator can see. The repo URL is not a parameter;
    it arrives on the GIT sink. List depth has no control on this node; the
    saved ``MAX_DEPTH`` is what sized the list.
    """
    label_tag = f"{tag_prefix}::label_combo"
    if not dpg.does_item_exist(label_tag):
        return {}
    label = (dpg.get_value(label_tag) or "").strip()
    node = _LIVE.get(tag_prefix)
    depth = node._max_depth if node is not None else DEFAULT_DEPTH
    return {
        PARAM_ISSUE_LABEL: label or DEFAULT_LABEL,
        PARAM_MAX_DEPTH: str(depth),
    }


def main() -> None:
    raise SystemExit(
        "Work Dispatcher FE is graph-hosted. Drop it from the MegaDesk Catalog."
    )


if __name__ == "__main__":
    main()
