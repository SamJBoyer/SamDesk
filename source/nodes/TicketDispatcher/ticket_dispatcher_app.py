"""Ticket Dispatcher — a human gate that hands labeled git issues to CursorCloudFactory.

Changing the gh cable clears the board. A poll result is applied only for
the URL it was fetched for, so a listing still in flight for the previous
repo cannot repaint the new one.
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
import redis
from samdesk_contracts import (
    clear_fe_error,
    coerce_parameters,
    log_fe_error,
    redis_connect,
    resolve_redis_url,
)
from samdesk_ui import layout
from samdesk_contracts.chrome import (
    FRAME,
    MUTED,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
    STATUS_WARN,
)
from samdesk_contracts.human_gate import (
    LABEL_AGENT_READY,
    check_repo,
    extract_issue_pictures,
    list_labeled_issues,
    list_repo_labels,
    normalize_repo_url,
    parse_github_repo,
)
from samdesk_ui.cables import (
    dispatch_to_connected_sinks,
    add_gh_pin,
    add_whatwhy_pin,
    add_when_pin,
    connected_gh_url,
    current_graph,
)
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import remote as remote_wire
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.work import (
    WorkUndelivered,
    WorkUnrouted,
)
from samdesk_ui.zoom import scaled_size, snap_style

DEFAULT_LABEL = LABEL_AGENT_READY

# What Redis says about a ticket. A ticket with neither is offered on the board.
CLAIMED = "claimed"
FAILED = "failed"
# CLOUDFINISHED entries read back when settling orders; newest first.
FINISHED_LOOKBACK = 500
# An order this process sent holds its ticket only while nothing else in Redis
# knows it: no run, no remote queue entry, no settled row. If none of those
# appears inside this window the order never reached a factory (a dead stage,
# a factory that was not running), so the ticket returns to the board.
SESSION_CLAIM_TTL_SEC = 15 * 60
_FAILURE_REASONS = {
    cloud_wire.STATUS_STARTUP_ERROR: "could not start",
    cloud_wire.STATUS_ERROR: "run failed",
}

# Graph parameters this node recognizes; declared in parameters.yaml.
PARAM_ISSUE_LABEL = "ISSUE_LABEL"
PARAM_MAX_DEPTH = "MAX_DEPTH"

ROW_H = layout.ROW_H
# Same cap as Merge Resolver: default 2, hard limit 20.
# The well grows with the tickets up to this many rows, then scrolls.
DEFAULT_DEPTH = 2
MAX_DEPTH_LIMIT = 20
DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = 3 * ROW_H + layout.well_height(DEFAULT_DEPTH) + 4 * layout.ITEM_SPACING[1]

ELLIPSIS = "…"

# Keep live instances alive while their embed windows exist.
_LIVE: dict[str, "TicketDispatcher"] = {}

_ROW_THEME = "TicketDispatcher::row_theme"


def _row_theme() -> str:
    """Rows read as a list: labels start at the left, a disarmed row goes quiet."""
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


def _clamp_depth(value: object) -> int:
    try:
        depth = int(value)
    except (TypeError, ValueError):
        return DEFAULT_DEPTH
    return max(1, min(MAX_DEPTH_LIMIT, depth))


def _hide_pin_spacer(pin: str) -> None:
    for spacer in dpg.get_item_children(pin, 1) or ():
        dpg.configure_item(spacer, show=False)


@dataclass
class IssueTicket:
    id: int
    name: str
    body: str
    url: str
    failed: bool = False
    reason: str = ""


def _ticket_id(value: object) -> Optional[int]:
    """Issue number from LIST_TICKETS. ``None`` when it is not a positive id."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    text = str(value or "").strip().lstrip("#")
    if text.isdigit() and int(text) > 0:
        return int(text)
    return None


def _order_target(fields: Mapping[str, str]) -> Optional[tuple[tuple[str, str], int]]:
    """``((owner, repo), issue number)`` a WORK or run hash names, else ``None``."""
    raw = str(fields.get("issue") or fields.get("ticket") or "").strip().lstrip("#")
    if not raw.isdigit():
        return None
    parsed = parse_github_repo(str(fields.get("repo_url") or ""))
    if parsed is None:
        slug = str(fields.get("repo") or "").strip()
        if slug.count("/") != 1:
            return None
        parsed = (slug.split("/")[0], slug.split("/")[1])
    return (parsed[0].lower(), parsed[1].lower()), int(raw)


def _durable_outcomes(client, order_ids: Mapping[str, int]) -> dict[str, dict[str, str]]:
    """``CLOUDSETTLED`` rows for these orders. Empty when the hash was never written.

    A stream page is not the whole history. The hash is, and it carries ``seq``
    so two outcomes for one ticket still have an order after the stream trims.
    """
    ids = [order_id for order_id in order_ids if order_id]
    if not ids:
        return {}
    rows: list = []
    try:
        pipe = client.pipeline()
    except Exception:
        pipe = None
    if pipe is None:
        for order_id in ids:
            try:
                rows.append(client.hgetall(cloud_wire.cloudsettled_key(order_id)) or {})
            except Exception:
                rows.append({})
    else:
        for order_id in ids:
            pipe.hgetall(cloud_wire.cloudsettled_key(order_id))
        try:
            rows = list(pipe.execute())
        except Exception:
            return {}
    out: dict[str, dict[str, str]] = {}
    for order_id, raw in zip(ids, rows):
        if not raw:
            continue
        try:
            parsed = cloud_wire.parse_cloudfinished(raw)
        except ValueError:
            continue
        parsed["seq"] = str(raw.get("seq") or "")
        out[order_id] = parsed
    return out


def _issue_claims(
    client,
    owner: str,
    repo: str,
    session_orders: set[str],
) -> dict[int, tuple[str, str]]:
    """Which tickets on ``owner/repo`` Redis says are taken, and which failed.

    The registry the factories already keep is the record; nothing on GitHub
    is consulted. ``{number: (CLAIMED, "")}`` is a ticket with an order that is
    still live: a run on a VM, a run that has handed its pull request to
    GitHub, an order held for a remote machine, or an order this process just
    sent. ``{number: (FAILED, reason)}`` is a ticket whose newest settled
    order errored. A ticket whose newest order was cancelled, or that has no
    order at all, is absent: it is offered again.

    A WORK hash with no run and no outcome that this process did not send and
    no remote machine is holding never started. It is not a claim.
    """
    wanted = (owner.lower(), repo.lower())
    targets: dict[str, int] = {}
    for fields in work_wire.list_work(client):
        target = _order_target(fields)
        order_id = str(fields.get("order_id") or "").strip()
        if target and target[0] == wanted and order_id:
            targets[order_id] = target[1]

    runs: dict[str, dict[str, str]] = {}
    for prefix in (cloud_wire.CLOUDRUN_PREFIX, remote_wire.REMOTERUN_PREFIX):
        for key in client.scan_iter(match=f"{prefix}*", count=100):
            fields = client.hgetall(key)
            try:
                run = cloud_wire.parse_cloudrun(fields)
            except ValueError:
                continue
            runs[run["order_id"]] = run
            target = _order_target(run)
            if target and target[0] == wanted:
                targets.setdefault(run["order_id"], target[1])

    outcomes: dict[str, tuple[int, str]] = {}
    entries = client.xrevrange(cloud_wire.CLOUDFINISHED_STREAM, count=FINISHED_LOOKBACK)
    for rank, (_entry_id, fields) in enumerate(entries or []):
        try:
            parsed = cloud_wire.parse_cloudfinished(fields)
        except ValueError:
            continue
        outcomes.setdefault(parsed["order_id"], (rank, parsed["status"]))
    durable = _durable_outcomes(client, targets)

    held: set[str] = set()
    for key in client.scan_iter(match=f"{remote_wire.CLOUDQUEUE_PREFIX}*", count=100):
        held.update(remote_wire.parse_queue_ids(client.lrange(key, 0, -1)))

    claimed: set[int] = set()
    newest: dict[int, tuple[int, str]] = {}
    for order_id, number in targets.items():
        run = runs.get(order_id)
        remembered = durable.get(order_id)
        if remembered and (
            remembered["pr_url"]
            or remembered["status"] == cloud_wire.STATUS_FINISHED
        ):
            # Handoff drops the live hash. The ticket stays taken.
            claimed.add(number)
            continue
        if run and (run["pr_url"] or run["status"] not in cloud_wire.TERMINAL_STATUSES):
            claimed.add(number)
            continue
        if remembered is not None:
            try:
                seq = int(remembered.get("seq") or "0")
            except ValueError:
                seq = 0
            # A hash outranks anything still inside the stream window.
            rank = -seq if seq else -(10**9)
            if number not in newest or rank < newest[number][0]:
                newest[number] = (rank, remembered["status"])
            continue
        settled = outcomes.get(order_id)
        if settled is not None:
            if number not in newest or settled[0] < newest[number][0]:
                newest[number] = settled
            continue
        if run is None and (order_id in session_orders or order_id in held):
            claimed.add(number)

    claims: dict[int, tuple[str, str]] = {}
    for number, (_rank, status) in newest.items():
        if status in _FAILURE_REASONS:
            claims[number] = (FAILED, _FAILURE_REASONS[status])
    for number in claimed:
        claims[number] = (CLAIMED, "")
    return claims


class TicketDispatcher:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        self._ui_queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._poll_thread: Optional[threading.Thread] = None
        self._state_lock = threading.Lock()
        values = coerce_parameters(parameters)
        # Repo URL comes only from the GH sink, copied in on each frame.
        self._current_repo_url = ""
        self._label = values.get(PARAM_ISSUE_LABEL, "").strip() or DEFAULT_LABEL
        self._max_depth = _clamp_depth(values.get(PARAM_MAX_DEPTH, "") or DEFAULT_DEPTH)
        self._labels_for = ""
        self._tickets: dict[int, IssueTicket] = {}
        # Orders this node published, with when (``time.monotonic``). A WORK
        # hash nobody has picked up yet is only known to be live while this
        # process remembers sending it, and only for ``SESSION_CLAIM_TTL_SEC``.
        self._session_orders: dict[str, float] = {}
        self._redis: Optional[redis.Redis] = None
        self.redis_url = resolve_redis_url()
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._row_layouts: dict[int, layout.LayoutScope] = {}
        self._zoom = 1.0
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

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        """Fill the hosted node with the ticket board."""
        self._root_tag = tag_prefix
        _ = width, height

        # layout.png draws the GH sink above the When sink, with target label
        # and max depth beside the WHATWHY source. The lamp stays on the GH
        # row. The When sink shares the title row so that empty pin does not
        # open a blank band. Content lives on the pin attributes.
        when_pin = add_when_pin(
            tag_prefix,
            role="in",
            node="TicketDispatcher",
            on_pulse=self.poll_remote,
            caption="",
        )
        gh_pin = add_gh_pin(
            tag_prefix, role="in", node="TicketDispatcher", caption=""
        )
        whatwhy_pin = add_whatwhy_pin(
            tag_prefix, role="out", node="TicketDispatcher", caption=""
        )
        for pin in (when_pin, gh_pin, whatwhy_pin):
            _hide_pin_spacer(pin)
        self._seat_poll_pin(when_pin)
        layout.tooltip(gh_pin, "gh sink")
        layout.tooltip(when_pin, "poll the remote")
        layout.tooltip(whatwhy_pin, "whatwhy")

        with self._layout:
            head = dpg.add_group(parent=gh_pin)
            dpg.bind_item_theme(head, layout.node_body_theme())
            with layout.row(head, self._tag("status_row")):
                layout.lamp(
                    self._tag("status_row"),
                    self._tag("conn_light_dl"),
                    self._tag("conn_light"),
                    MUTED,
                    tooltip="green: connected · red: error · grey: idle",
                )
                layout.status_line(
                    self._tag("status_row"),
                    self._tag("status_text"),
                    "Idle",
                    color=MUTED,
                    tooltip="labeled issues on the cabled repo",
                )

            controls = dpg.add_group(parent=whatwhy_pin)
            dpg.bind_item_theme(controls, layout.node_body_theme())
            layout.list_row(
                controls,
                self._tag("label_row"),
                [
                    (
                        "combo",
                        layout.FLEX,
                        self._tag("label_combo"),
                        {
                            "items": [self._label],
                            "default_value": self._label,
                            "callback": self._on_label_changed,
                            "tooltip": "target label",
                        },
                    ),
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
                            "tooltip": "rows the board shows before it scrolls",
                        },
                    ),
                ],
            )

            body = dpg.add_node_attribute(parent=parent, attribute_type=dpg.mvNode_Attr_Static)
            dpg.bind_item_theme(body, layout.node_body_theme())
            # Reserved at MAX_DEPTH in _apply_layout so the node does not
            # resize as tickets arrive. Extra tickets scroll.
            layout.list_well(
                body,
                self._tag("ticket_scroll"),
                self._max_depth,
                scope=layout.LayoutScope(),
            )
            dpg.configure_item(self._tag("ticket_scroll"), no_scrollbar=True)

        dpg.set_item_user_data(parent, self._attach())
        self._apply_layout()
        self._start_services()
        _LIVE[tag_prefix] = self

    def _seat_poll_pin(self, pin: str) -> None:
        """Park the When sink above the body so it sits under the title bar."""
        node = self._root_tag
        if not dpg.does_item_exist(node):
            return
        children = dpg.get_item_children(node, slot=1) or []
        if not children:
            return
        if dpg.does_item_exist(pin):
            dpg.move_item(pin, parent=node, before=children[0])

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def _attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            self._zoom = float(getattr(bus, "zoom", 1.0) or 1.0)
            bus.attach(
                key,
                evaluate=self._evaluate,
                apply_zoom=self._apply_zoom,
                zoomable=self.zoomable_items(),
            )

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def _start_services(self) -> None:
        if self._poll_thread and self._poll_thread.is_alive():
            return
        self._stop.clear()
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()

    def _evaluate(self, dt: float) -> None:
        _ = dt
        self._on_frame()

    def _on_frame(self) -> None:
        if not dpg.does_item_exist(self._root_tag):
            return
        self._sync_url_from_connection()
        self._drain_ui_queue()

    def shutdown(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._poll_thread:
            self._poll_thread.join(timeout=2.0)
            self._poll_thread = None
        client, self._redis = self._redis, None
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
        _LIVE.pop(self._root_tag, None)

    def _sync_url_from_connection(self) -> None:
        url = connected_gh_url(self._root_tag) or ""
        with self._state_lock:
            previous = self._current_repo_url
            self._current_repo_url = url
        if previous == url:
            return
        # First attach only records the URL. Cabling git does not fetch, and
        # the board stays Idle until a poll. Moving or dropping the cable
        # clears tickets that belonged to the previous URL.
        if not previous:
            return
        self._clear_board()

    def _clear_board(self) -> None:
        self._clear_rows()
        if self._current_repo_url:
            self._set_status("Idle", MUTED)
        else:
            self._set_status("No Git connection", MUTED)

    def _accepts_repo(self, fetched_for: object) -> bool:
        """Poll messages carry the URL they were fetched for. Fixtures omit it."""
        if fetched_for is None:
            return True
        return str(fetched_for) == self._current_repo_url

    def _on_label_changed(self, sender, app_data, user_data=None) -> None:
        """Remember the label. The next poll input fetches that queue."""
        _ = sender, user_data
        chosen = (app_data or "").strip() or DEFAULT_LABEL
        with self._state_lock:
            self._label = chosen
        self._clear_rows()
        self._ui_queue.put(("status", "Idle", MUTED))

    def list_tickets(self) -> list[dict[str, str]]:
        """Tickets on the board. ``id`` is what SEND_TICKET takes."""
        return [
            {
                "id": str(ticket.id),
                "title": ticket.name,
                "url": ticket.url,
                "failed": "1" if ticket.failed else "",
                "reason": ticket.reason,
            }
            for ticket in self._tickets.values()
        ]

    def send_ticket(self, ticket_id: object) -> bool:
        """Dispatch one id from LIST_TICKETS. Same path as the row button."""
        issue_id = _ticket_id(ticket_id)
        if issue_id is None or issue_id not in self._tickets:
            return False
        self._on_ticket_pressed(None, None, issue_id)
        return issue_id not in self._tickets

    def change_target_label(self, label: str) -> bool:
        """Point the label combo at ``label``. The next poll fetches that queue."""
        chosen = (label or "").strip() or DEFAULT_LABEL
        self._on_label_changed(None, chosen)
        tag = self._tag("label_combo")
        if dpg.does_item_exist(tag):
            items = list(dpg.get_item_configuration(tag).get("items") or [])
            if chosen not in items:
                items.append(chosen)
                dpg.configure_item(tag, items=items)
            dpg.set_value(tag, chosen)
        return self._label == chosen

    def poll_remote(self) -> None:
        """Fetch labeled issues from the cabled gh remote.

        A WHEN cable calls this. The gh URL is copied here, on
        the UI thread, and the fetch runs once. Nothing polls on a timer.
        """
        self._sync_url_from_connection()
        self._wake.set()

    def _clear_rows(self) -> None:
        for ticket_id in list(self._tickets):
            self._remove_ticket(ticket_id)
        self._apply_layout()

    def _remove_ticket(self, ticket_id: int) -> None:
        row = self._tag(f"ticket_row_{ticket_id}")
        if dpg.does_item_exist(row):
            dpg.delete_item(row)
        self._tickets.pop(ticket_id, None)
        scope = self._row_layouts.pop(ticket_id, None)
        if scope is not None:
            scope.release()

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait()
            if self._stop.is_set():
                return
            self._wake.clear()
            try:
                self._fetch_once()
            except Exception as exc:  # noqa: BLE001 - a later poll must still run
                with self._state_lock:
                    url = self._current_repo_url
                message = f"Poll failed: {exc}"
                log_fe_error("TicketDispatcher", message, exc, instance=self._root_tag)
                self._ui_queue.put(("status", message, STATUS_FAIL, url))

    def _fetch_once(self) -> None:
        with self._state_lock:
            url = self._current_repo_url
            label = self._label

        if not url:
            self._ui_queue.put(("status", "No Git connection", MUTED, ""))
            return

        parsed = parse_github_repo(url)
        if not parsed:
            self._ui_queue.put(
                (
                    "status",
                    "Unsupported URL (GitHub https or SSH required)",
                    STATUS_FAIL,
                    url,
                )
            )
            return

        owner, repo = parsed
        repo_url = normalize_repo_url(url, owner, repo)
        ok, issues, err = self._fetch_labeled(owner, repo, label, url)

        if not ok:
            self._ui_queue.put(("status", err or "Connection failed", STATUS_FAIL, url))
            return

        failed = sum(1 for issue in issues if issue.failed)
        ready = len(issues) - failed
        note = f"Connected — {ready} {label} issue(s)"
        if failed:
            note = f"{note}, {failed} failed"
        self._ui_queue.put(("status", note, STATUS_OK, url))
        for issue in issues:
            issue.url = repo_url
        self._ui_queue.put(("sync", issues, url))

    def _refresh_labels(
        self, owner: str, repo: str, fetched_for: Optional[str] = None
    ) -> None:
        """Offer the repo's own labels once per repo, so the target is real."""
        slug = f"{owner}/{repo}"
        if self._labels_for == slug:
            return
        ok, labels, _err = list_repo_labels(owner, repo)
        if not ok:
            return
        self._labels_for = slug
        self._ui_queue.put(("labels", labels, fetched_for))

    def _live_session_orders(self) -> set[str]:
        """Order ids still inside the claim window. Older ones are forgotten."""
        now = time.monotonic()
        with self._state_lock:
            for order_id, sent_at in list(self._session_orders.items()):
                if now - sent_at >= SESSION_CLAIM_TTL_SEC:
                    del self._session_orders[order_id]
            return set(self._session_orders)

    def _remember_orders(self, order_ids) -> None:
        now = time.monotonic()
        with self._state_lock:
            for order_id in order_ids:
                self._session_orders[str(order_id)] = now

    def _fetch_labeled(
        self,
        owner: str,
        repo: str,
        label: str,
        fetched_for: Optional[str] = None,
    ) -> tuple[bool, list[IssueTicket], Optional[str]]:
        ok, err = check_repo(owner, repo)
        if not ok:
            return False, [], err

        self._refresh_labels(owner, repo, fetched_for)

        ok, issues, err = list_labeled_issues(owner, repo, label)
        if not ok:
            return False, [], err

        # Without Redis the board cannot tell a taken ticket from a free one,
        # and offering a taken one would start a second agent on it.
        if self._redis is None:
            self._connect_redis()
        if self._redis is None:
            return False, [], "Redis unavailable — cannot tell which tickets are taken"
        sent = self._live_session_orders()
        try:
            claims = _issue_claims(self._redis, owner, repo, sent)
        except (redis.RedisError, OSError) as exc:
            self._redis = None
            return False, [], f"Redis read failed: {exc}"

        tickets: list[IssueTicket] = []
        for issue in issues:
            state, reason = claims.get(issue.number, ("", ""))
            if state == CLAIMED:
                continue
            tickets.append(
                IssueTicket(
                    id=issue.number,
                    name=issue.title,
                    body=issue.body,
                    url="",
                    failed=state == FAILED,
                    reason=reason,
                )
            )
        return True, tickets, None

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                msg = self._ui_queue.get_nowait()
            except queue.Empty:
                break

            kind = msg[0]
            if kind == "status":
                fetched_for = msg[3] if len(msg) > 3 else None
                if not self._accepts_repo(fetched_for):
                    continue
                self._set_status(msg[1], msg[2])
            elif kind == "labels":
                fetched_for = msg[2] if len(msg) > 2 else None
                if not self._accepts_repo(fetched_for):
                    continue
                self._set_label_items(msg[1])
            elif kind == "sync":
                fetched_for = msg[2] if len(msg) > 2 else None
                if not self._accepts_repo(fetched_for):
                    continue
                self._sync_tickets(msg[1])

    def _set_conn_light(self, color: tuple[int, int, int, int]) -> None:
        tag = self._tag("conn_light")
        if dpg.does_item_exist(tag):
            dpg.configure_item(tag, fill=color, color=color)

    def _set_status(self, text: str, color: tuple[int, int, int, int]) -> None:
        status = self._tag("status_text")
        if dpg.does_item_exist(status):
            dpg.set_value(status, text)
            dpg.configure_item(status, color=color)
        self._set_conn_light(color)
        if color == STATUS_FAIL:
            log_fe_error("TicketDispatcher", text, instance=self._root_tag)
        else:
            clear_fe_error("TicketDispatcher", instance=self._root_tag)

    def _set_label_items(self, labels: list[str]) -> None:
        tag = self._tag("label_combo")
        if not dpg.does_item_exist(tag):
            return
        items = list(labels)
        if self._label not in items:
            items.insert(0, self._label)
        dpg.configure_item(tag, items=items)
        dpg.set_value(tag, self._label)

    def _visible_rows(self) -> int:
        """Rows the well reserves. MAX_DEPTH is claimed up front.

        A submission larger than the cap is still seated, and the list
        scrolls. Nothing is dropped or rejected. Fewer tickets do not shrink
        the node.
        """
        return self._max_depth

    def _on_depth_changed(self, sender, app_data, user_data=None) -> None:
        _ = user_data
        depth = _clamp_depth(
            app_data if app_data is not None else dpg.get_value(sender)
        )
        self._max_depth = depth
        if dpg.does_item_exist(sender):
            dpg.set_value(sender, depth)
        self._apply_layout()

    def _apply_layout(self) -> None:
        scroll = self._tag("ticket_scroll")
        if dpg.does_item_exist(scroll):
            # The well is not on ``self._layout``. Its height is MAX_DEPTH,
            # which changes only when the depth field does.
            dpg.configure_item(
                scroll,
                width=scaled_size(layout.W_XL, self._zoom),
                height=layout.fitted_well_height(self._visible_rows(), self._zoom),
                show=True,
            )
        self._hold_depth()

    def _hold_depth(self) -> None:
        """Fill the rows MAX_DEPTH reserved that no ticket is using.

        A child window publishes no screen rect, so the unused part of the
        queue would not hold the node open. The filler sits under the tickets.
        """
        scroll = self._tag("ticket_scroll")
        pad = self._tag("depth_pad")
        if not dpg.does_item_exist(scroll):
            return
        height = _reserved_pad_height(len(self._tickets), self._visible_rows(), self._zoom)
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
        """Match each ticket row to the well's inner width after pixel snapping.

        Scaling the lamp and the label independently is a pixel wider than
        the padded well at some wheel steps, which scrolls the row sideways.
        """
        flex = layout.fitted_flex_width((layout.LAMP,), layout.W_XL, self._zoom)
        for ticket_id in self._tickets:
            btn = self._tag(f"ticket_btn_{ticket_id}")
            if dpg.does_item_exist(btn):
                dpg.configure_item(btn, width=flex)

    def _apply_zoom(self, zoom: float) -> None:
        self._zoom = float(zoom)
        self._layout.apply_zoom(self._zoom)
        for scope in self._row_layouts.values():
            scope.apply_zoom(self._zoom)
        self._fit_row_widths()
        self._apply_layout()
        for ticket in self._tickets.values():
            self._label_ticket(ticket)

    def _sync_tickets(self, issues: list[IssueTicket]) -> None:
        """Replace the board with the latest set; drop anything else.

        The set arrives already filtered: tickets Redis says are taken never
        reach it, and a ticket whose run failed comes back marked, which is
        the retry. MAX_DEPTH caps the well, not this list. Overflow scrolls,
        the way Merge Resolver keeps every conflicting pull.
        """
        visible = list(issues)
        live_ids = {issue.id for issue in visible}
        for ticket_id in list(self._tickets):
            if ticket_id not in live_ids:
                self._remove_ticket(ticket_id)
        for issue in visible:
            self._ensure_ticket_row(issue)
        self._apply_layout()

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
                self._paint_ticket(ticket)
                return
            dpg.delete_item(row_tag)
            scope = self._row_layouts.pop(ticket.id, None)
            if scope is not None:
                scope.release()
        self._add_ticket_row(ticket)
        self._paint_ticket(ticket)

    def _add_ticket_row(self, ticket: IssueTicket) -> None:
        parent = self._tag("ticket_scroll")
        if not dpg.does_item_exist(parent):
            return
        scope = layout.LayoutScope()
        lamp_tip = (
            (ticket.reason or "agent failed")
            if ticket.failed
            else "orange: waiting · red: failed"
        )
        layout.list_row(
            parent,
            self._tag(f"ticket_row_{ticket.id}"),
            [
                (
                    "lamp",
                    layout.LAMP,
                    self._tag(f"ticket_lamp_{ticket.id}"),
                    {
                        "dot": self._tag(f"ticket_lamp_dot_{ticket.id}"),
                        "color": self._lamp_color(ticket),
                        "tooltip": lamp_tip,
                    },
                ),
                (
                    "button",
                    layout.FLEX,
                    self._tag(f"ticket_btn_{ticket.id}"),
                    {
                        "label": "",
                        "callback": self._on_ticket_pressed,
                        "user_data": ticket.id,
                    },
                ),
            ],
            scope=scope,
        )
        btn = self._tag(f"ticket_btn_{ticket.id}")
        dpg.bind_item_theme(btn, _row_theme())
        self._add_tip(btn, ticket.name)
        # Failure marker for the canvas harness (layout-kit lamp is the visible dot).
        if ticket.failed:
            fail_tag = self._tag(f"ticket_fail_{ticket.id}")
            if not dpg.does_item_exist(fail_tag):
                dpg.add_text(
                    "",
                    parent=self._tag(f"ticket_row_{ticket.id}"),
                    tag=fail_tag,
                    show=False,
                )
        self._row_layouts[ticket.id] = scope
        if self._zoom != 1.0:
            scope.apply_zoom(self._zoom)
            self._fit_row_widths()

    def _lamp_color(self, ticket: IssueTicket) -> tuple[int, int, int, int]:
        if ticket.failed:
            return STATUS_FAIL
        if ticket.id in self._tickets:
            return STATUS_WARN
        return MUTED

    def _paint_ticket(self, ticket: IssueTicket) -> None:
        self._label_ticket(ticket)
        dot = self._tag(f"ticket_lamp_dot_{ticket.id}")
        if dpg.does_item_exist(dot):
            color = self._lamp_color(ticket)
            dpg.configure_item(dot, fill=color, color=color)
        self._set_tip(self._tag(f"ticket_btn_{ticket.id}"), ticket.name)
        fail_tag = self._tag(f"ticket_fail_{ticket.id}")
        if ticket.failed:
            if not dpg.does_item_exist(fail_tag) and dpg.does_item_exist(
                self._tag(f"ticket_row_{ticket.id}")
            ):
                dpg.add_text(
                    "",
                    parent=self._tag(f"ticket_row_{ticket.id}"),
                    tag=fail_tag,
                    show=False,
                )
        elif dpg.does_item_exist(fail_tag):
            dpg.delete_item(fail_tag)

    def _add_tip(self, tag: str, text: str) -> None:
        if dpg.does_item_exist(f"{tag}::tip"):
            return
        with dpg.tooltip(parent=tag, tag=f"{tag}::tip"):
            dpg.add_text(text, wrap=layout.W_XL, tag=f"{tag}::tip_text")

    def _set_tip(self, tag: str, text: str) -> None:
        tip_text = f"{tag}::tip_text"
        if dpg.does_item_exist(tip_text):
            dpg.set_value(tip_text, text)
            return
        if dpg.does_item_exist(tag):
            self._add_tip(tag, text)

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

    def _label_ticket(self, ticket: IssueTicket) -> None:
        btn = self._tag(f"ticket_btn_{ticket.id}")
        if not dpg.does_item_exist(btn):
            return
        pad = (2 * layout.FRAME_PADDING[0] + 4) * float(self._zoom)
        btn_w = float(dpg.get_item_configuration(btn).get("width") or 0)
        label = self._fit(ticket.name, btn, max(1.0, btn_w - pad))
        dpg.configure_item(btn, label=label)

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
        if parsed:
            owner, repo = parsed
            repo_url = normalize_repo_url(repo_url, owner, repo)

        status = self._tag("status_text")
        instructions = ticket.body or ticket.name
        pictures = extract_issue_pictures(ticket.body)
        issue = str(issue_id)
        contract = {
            "repo_url": repo_url,
            "title": ticket.name,
            "instructions": instructions,
            "auto_pr": True,
            "pictures": pictures,
            "issue": issue,
        }

        if self._redis is None:
            self._connect_redis()

        if self._redis is None:
            log_fe_error(
                "TicketDispatcher",
                "Redis unavailable — could not dispatch",
                instance=self._root_tag,
            )
            if dpg.does_item_exist(status):
                self._set_status("Redis unavailable — could not dispatch", STATUS_FAIL)
            return

        try:
            order_ids = dispatch_to_connected_sinks(
                self._redis, self._root_tag, contract, pin="whatwhy"
            )
            self._remember_orders(order_ids)
        except WorkUndelivered as exc:
            # Orders that did reach a listener still hold the ticket.
            self._remember_orders(exc.delivered)
            message = f"Not delivered #{issue_id}: {exc}"
            log_fe_error("TicketDispatcher", message, exc, instance=self._root_tag)
            if dpg.does_item_exist(status):
                self._set_status(message, STATUS_FAIL)
            if exc.delivered:
                self._remove_ticket(issue_id)
                self._apply_layout()
            return
        except WorkUnrouted:
            log_fe_error("TicketDispatcher", "no WHATWHY sink", instance=self._root_tag)
            if dpg.does_item_exist(status):
                self._set_status("no WHATWHY sink", STATUS_FAIL)
            return
        except ValueError as exc:
            log_fe_error(
                "TicketDispatcher",
                f"Cannot dispatch #{issue_id}: {exc}",
                exc,
                instance=self._root_tag,
            )
            if dpg.does_item_exist(status):
                self._set_status(f"Cannot dispatch #{issue_id}: {exc}", STATUS_FAIL)
            return
        except redis.RedisError as exc:
            log_fe_error(
                "TicketDispatcher",
                f"Redis publish failed: {exc}",
                exc,
                instance=self._root_tag,
            )
            if dpg.does_item_exist(status):
                self._set_status(f"Redis publish failed: {exc}", STATUS_FAIL)
            self._redis = None
            return

        note = f"Dispatched #{issue_id} → {len(order_ids)} WORK"
        self._remove_ticket(issue_id)
        self._apply_layout()
        if dpg.does_item_exist(status):
            self._set_status(note, STATUS_PENDING)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    """Module-level builder for FeSpec / SamDesk graph hosting."""
    TicketDispatcher(parameters).build_ui(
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


def list_tickets(tag_prefix: str) -> list[dict[str, str]]:
    """LIST_TICKETS. Tickets on the hosted board. Empty when nothing is hosted."""
    node = _LIVE.get(tag_prefix)
    return [] if node is None else node.list_tickets()


def send_ticket(tag_prefix: str, ticket_id: object) -> bool:
    """SEND_TICKET. Dispatch ``ticket_id`` from LIST_TICKETS."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.send_ticket(ticket_id)


def change_target_label(tag_prefix: str, label: str) -> bool:
    """CHANGE_TARGET_LABEL. Point the board at ``label``. The next poll fetches it."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.change_target_label(label)


def read_parameters(tag_prefix: str) -> dict[str, str]:
    """Current parameter values of the instance hosted under ``tag_prefix``.

    Reads the widgets rather than the instance's own fields, so what the graph
    captures is what the operator can see. The repo URL is not a parameter;
    it arrives on the GH sink. ``MAX_DEPTH`` is Merge Resolver's cap: how many
    rows the queue shows before it scrolls (default 2, limit 20).
    """
    label_tag = f"{tag_prefix}::label_combo"
    depth_tag = f"{tag_prefix}::max_depth"
    if not dpg.does_item_exist(label_tag) or not dpg.does_item_exist(depth_tag):
        return {}
    label = (dpg.get_value(label_tag) or "").strip()
    return {
        PARAM_ISSUE_LABEL: label or DEFAULT_LABEL,
        PARAM_MAX_DEPTH: str(_clamp_depth(dpg.get_value(depth_tag))),
    }


_PREVIEW_ROWS = {
    "one": [IssueTicket(41, "queued-ticket", "Do the thing.", "")],
    "many": [
        IssueTicket(41, "queued-ticket", "Do the thing.", ""),
        IssueTicket(50, "Write the docs", "Document the gate.", ""),
        IssueTicket(88, "Stream the logs", "Tail the session file.", ""),
    ],
    "long": [
        IssueTicket(
            131,
            "Rework the supervisor so every node restarts after a canvas reload",
            "Keep the branch's own changes intact.",
            "",
        )
    ],
}


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply."""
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
        label = node._label
        node._ui_queue.put(
            ("status", f"Connected — {len(rows)} {label} issue(s)", STATUS_OK)
        )
        node._ui_queue.put(("sync", list(rows)))

    depth = max(DEFAULT_DEPTH, len(rows))
    return {"parameters": {PARAM_MAX_DEPTH: str(depth)}, "feed": feed}


def main() -> None:
    raise SystemExit(
        "Ticket Dispatcher FE is graph-hosted. Drop it from the SamDesk Catalog."
    )


if __name__ == "__main__":
    main()
