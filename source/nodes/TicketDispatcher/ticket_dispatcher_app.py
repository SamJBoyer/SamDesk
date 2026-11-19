"""Ticket Dispatcher — a human gate that hands labeled git issues to CursorCloudFactory.

Changing the repo cable clears the board. A poll result is applied only for
the URL it was fetched for, so a listing still in flight for the previous
repo cannot repaint the new one.
"""

from __future__ import annotations

import queue
from dataclasses import dataclass
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
import redis
from samdesk_contracts import log_fe_error
from samdesk_ui import layout
from samdesk_ui.board import (
    PollBoard,
    clamp_depth,
    hide_pin_spacers,
    row_id,
    row_theme,
)
from samdesk_contracts.chrome import (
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
    add_repo_pin,
    add_work_order_pin,
    add_when_pin,
)
from samdesk_contracts.wire.claims import (
    CLAIMED,
    FAILED,
    SESSION_CLAIM_TTL_SEC,
    SessionOrders,
    issue_claims,
)
from samdesk_contracts.wire.work import (
    WorkUndelivered,
    WorkUnrouted,
)

DEFAULT_LABEL = LABEL_AGENT_READY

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


# Keep live instances alive while their embed windows exist.
_LIVE: dict[str, "TicketDispatcher"] = {}

@dataclass
class IssueTicket:
    id: int
    name: str
    body: str
    url: str
    failed: bool = False
    reason: str = ""


class TicketDispatcher(PollBoard):
    NODE = "TicketDispatcher"
    WELL = "ticket_scroll"
    ROW_GROUP = "ticket_row_{}"
    ROW_BUTTON = "ticket_btn_{}"
    live = _LIVE

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        self._label = self._values.get(PARAM_ISSUE_LABEL, "").strip() or DEFAULT_LABEL
        self._labels_for = ""
        # Orders this node published. A WORK hash nobody has picked up yet is
        # only known to be live while this process remembers sending it, and
        # only for ``SESSION_CLAIM_TTL_SEC``.
        self._sessions = SessionOrders(SESSION_CLAIM_TTL_SEC)

    @property
    def _session_orders(self) -> dict[str, float]:
        """Order id -> ``time.monotonic()`` at send (the ``SessionOrders`` map)."""
        return self._sessions.sent

    @_session_orders.setter
    def _session_orders(self, value: dict[str, float]) -> None:
        self._sessions.sent = dict(value)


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

        # layout.png draws the REPO sink above the When sink, with target label
        # and max depth beside the WORK_ORDER source. The lamp stays on the REPO
        # row. The When sink shares the title row so that empty pin does not
        # open a blank band. Content lives on the pin attributes.
        when_pin = add_when_pin(
            tag_prefix,
            role="in",
            node="TicketDispatcher",
            on_pulse=self.poll_remote,
            caption="",
        )
        repo_pin = add_repo_pin(
            tag_prefix, role="in", node="TicketDispatcher", caption=""
        )
        work_order_pin = add_work_order_pin(
            tag_prefix, role="out", node="TicketDispatcher", caption=""
        )
        for pin in (when_pin, repo_pin, work_order_pin):
            hide_pin_spacers(pin)
        self._seat_poll_pin(when_pin)
        layout.tooltip(repo_pin, "repo sink")
        layout.tooltip(when_pin, "poll the remote")
        layout.tooltip(work_order_pin, "work order")

        with self._layout:
            head = dpg.add_group(parent=repo_pin)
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

            controls = dpg.add_group(parent=work_order_pin)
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
            for ticket in self._rows.values()
        ]

    def send_ticket(self, ticket_id: object) -> bool:
        """Dispatch one id from LIST_TICKETS. Same path as the row button."""
        issue_id = row_id(ticket_id)
        if issue_id is None or issue_id not in self._rows:
            return False
        self._on_ticket_pressed(None, None, issue_id)
        return issue_id not in self._rows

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
        return self._sessions.live()

    def _remember_orders(self, order_ids) -> None:
        self._sessions.remember(order_ids)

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
            claims = issue_claims(self._redis, owner, repo, sent)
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

    def _set_label_items(self, labels: list[str]) -> None:
        tag = self._tag("label_combo")
        if not dpg.does_item_exist(tag):
            return
        items = list(labels)
        if self._label not in items:
            items.insert(0, self._label)
        dpg.configure_item(tag, items=items)
        dpg.set_value(tag, self._label)

    def _sync_tickets(self, issues: list[IssueTicket]) -> None:
        """Replace the board with the latest set; drop anything else.

        The set arrives already filtered: tickets Redis says are taken never
        reach it, and a ticket whose run failed comes back marked, which is
        the retry. MAX_DEPTH caps the well, not this list. Overflow scrolls,
        the way Merge Resolver keeps every conflicting pull.
        """
        visible = list(issues)
        live_ids = {issue.id for issue in visible}
        for ticket_id in list(self._rows):
            if ticket_id not in live_ids:
                self._drop_row(ticket_id)
        for issue in visible:
            self._ensure_ticket_row(issue)
        self._apply_layout()

    def _ensure_ticket_row(self, ticket: IssueTicket) -> None:
        row_tag = self._tag(f"ticket_row_{ticket.id}")
        previous = self._rows.get(ticket.id)
        self._rows[ticket.id] = ticket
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
        dpg.bind_item_theme(btn, row_theme("TicketDispatcher"))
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
        if ticket.id in self._rows:
            return STATUS_WARN
        return MUTED

    def _paint_ticket(self, ticket: IssueTicket) -> None:
        self._label_row(ticket)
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

    def _label_row(self, ticket: IssueTicket) -> None:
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
        ticket = self._rows.get(issue_id)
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
                self._redis, self._root_tag, contract, pin="work_order"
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
                self._drop_row(issue_id)
                self._apply_layout()
            return
        except WorkUnrouted:
            log_fe_error("TicketDispatcher", "no WORK_ORDER sink", instance=self._root_tag)
            if dpg.does_item_exist(status):
                self._set_status("no WORK_ORDER sink", STATUS_FAIL)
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
        self._drop_row(issue_id)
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
    it arrives on the REPO sink. ``MAX_DEPTH`` is Merge Resolver's cap: how many
    rows the queue shows before it scrolls (default 2, limit 20).
    """
    label_tag = f"{tag_prefix}::label_combo"
    depth_tag = f"{tag_prefix}::max_depth"
    if not dpg.does_item_exist(label_tag) or not dpg.does_item_exist(depth_tag):
        return {}
    label = (dpg.get_value(label_tag) or "").strip()
    return {
        PARAM_ISSUE_LABEL: label or DEFAULT_LABEL,
        PARAM_MAX_DEPTH: str(clamp_depth(dpg.get_value(depth_tag))),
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
