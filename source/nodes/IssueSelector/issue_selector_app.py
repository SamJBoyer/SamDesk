"""Issue Selector — a human gate that hands labeled git issues onward.

The output multiplexer picks what a row press does. WORK_ORDER publishes a
work hash (the issue is the command, and the cabled TARGET is the ref). A
missing TARGET, or a blank one, leaves the ref empty; the factory chooses
the base branch. COMMAND broadcasts the issue text. TARGET broadcasts the
issue reference. Neither of those claims the ticket.

Changing the repo cable clears the board. A poll result is applied only for
the URL it was fetched for, so a listing still in flight for the previous
repo cannot repaint the new one.
"""

from __future__ import annotations

import queue
import time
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
    CONNECTION_LAMP_TIP,
    MUTED,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
    STATUS_WARN,
    connecting_lamp,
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
    add_command_pin,
    add_repo_pin,
    add_target_pin,
    add_when_pin,
    add_work_order_pin,
    broadcast_command,
    broadcast_target,
    connected_repo,
    connected_target,
    current_graph,
    dispatch_to_connected_inputs,
    emit_when,
    pin_tag,
)
from samdesk_ui.mux import MUX, set_mux_tooltip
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
PARAM_MUX = "MUX"

# Clockwise from the top. WORK_ORDER is first so a saved graph with no MUX
# keeps today's dispatch path.
_OUTPUTS = (
    ("work_order", "work_order"),
    ("command", "command"),
    ("target", "target"),
)
_MODE_LABEL = {
    "work_order": "WORK_ORDER",
    "command": "COMMAND",
    "target": "TARGET",
}

ROW_H = layout.ROW_H
# Center distance for two pins on one edge. A triangle extends half of
# PinTriangleSideLength (11 → 5.5). A quad extends half of PinQuadSideLength
# (8.5 → 4.25). A circle extends PinCircleRadius (6.5). 13px clears a circle
# against a triangle, and it clears PinHoverRadius (12) so the next pin's
# center sits outside this pin's hover. One slot is under a row height.
_PIN_SLOT = 13
# Same cap as Merge Resolver: default 2, hard limit 20.
# The well grows with the tickets up to this many rows, then scrolls.
DEFAULT_DEPTH = 2
MAX_DEPTH_LIMIT = 20
# The ring sits on the header row, so the face is one list wide.
DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    layout.ROW_H
    + MUX
    + layout.well_height(DEFAULT_DEPTH)
    + 3 * _PIN_SLOT
    + 4 * layout.ITEM_SPACING[1]
    + 2 * layout.NODE_PADDING[1]
)


# Keep live instances alive while their embed windows exist.
_LIVE: dict[str, "IssueSelector"] = {}

@dataclass
class IssueTicket:
    id: int
    name: str
    body: str
    url: str
    failed: bool = False
    reason: str = ""


class IssueSelector(PollBoard):
    NODE = "IssueSelector"
    WELL = "ticket_scroll"
    ROW_GROUP = "ticket_row_{}"
    ROW_BUTTON = "ticket_btn_{}"
    live = _LIVE

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        self._label = self._values.get(PARAM_ISSUE_LABEL, "").strip() or DEFAULT_LABEL
        self._labels_for = ""
        self._cable_signature: tuple | None = None
        # True while the status line is the mode explanation, so a cable
        # change can rewrite it. A dispatch or a poll result is not rewritten.
        self._status_resting = True
        # The connection lamp is not the status line. off until a poll,
        # then connecting, connected, or error. ``_face`` is set once the
        # Dear PyGui context exists; a headless poll must not touch it.
        self._conn_phase = "off"
        self._face = False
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
        self._face = True
        _ = width, height

        # A node attribute is a row, and a bare one has no height. The four
        # outputs used to share one point. Create them between the rows that
        # already exist, each tooltip immediately after its pin: a later move
        # leaves the tooltip behind, and Dear PyGui will not reparent one.
        when_pin = add_when_pin(
            tag_prefix,
            role="in",
            node="IssueSelector",
            on_pulse=self.poll_remote,
            caption="",
        )
        hide_pin_spacers(when_pin)
        self._seat_poll_pin(when_pin)
        layout.tooltip(when_pin, "poll the remote")

        repo_pin = add_repo_pin(
            tag_prefix, role="in", node="IssueSelector", caption=""
        )
        hide_pin_spacers(repo_pin)
        layout.tooltip(repo_pin, "repo input")

        # Under the status row.
        work_out = add_work_order_pin(
            tag_prefix, role="out", node="IssueSelector", caption=""
        )
        self._seat_output_pin(
            work_out, "work order — the issue, on the target branch", slot=True
        )

        target_pin = add_target_pin(
            tag_prefix, role="in", node="IssueSelector", caption=""
        )
        hide_pin_spacers(target_pin)
        layout.tooltip(target_pin, "target input — branch a work order acts on")

        # Between the controls and the list.
        command_out = add_command_pin(
            tag_prefix, role="out", node="IssueSelector", caption=""
        )
        self._seat_output_pin(
            command_out, "command — the issue title and body", slot=True
        )

        # The list rides on this pin, so the quad sits on the list.
        target_out = add_target_pin(
            tag_prefix, role="out", node="IssueSelector", caption=""
        )
        self._seat_output_pin(
            target_out, "target — the issue reference", slot=False
        )

        with self._layout:
            head = dpg.add_group(parent=repo_pin)
            dpg.bind_item_theme(head, layout.node_body_theme())
            with layout.row(head, self._tag("status_row")):
                layout.lamp(
                    self._tag("status_row"),
                    self._tag("conn_light_dl"),
                    self._tag("conn_light"),
                    STATUS_FAIL,
                    tooltip=CONNECTION_LAMP_TIP,
                )
                # The sentence used to sit in this row. The lamp is the status.
                # The value stays for tests and the face reader.
                layout.status_line(
                    self._tag("status_row"),
                    self._tag("status_text"),
                    self._resting_line(),
                    color=MUTED,
                    show=False,
                )

            # layout.png: the ring is one control tall, beside the label and
            # the depth. The list is the full width under that row.
            column = dpg.add_group(parent=target_pin, tag=self._tag("column"))
            dpg.bind_item_theme(column, layout.node_body_theme())
            band = dpg.add_group(parent=column, horizontal=True, tag=self._tag("band"))
            layout.list_row(
                band,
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
                total=layout.W_XL - MUX - layout.ITEM_SPACING[0],
            )
            # Reserved at MAX_DEPTH in _apply_layout so the node does not
            # resize as tickets arrive. Extra tickets scroll. The well is not
            # on self._layout; depth changes its height by hand. It lives on
            # the TARGET output so that pin is not a second empty slot.
            well_host = dpg.add_group(parent=target_out, tag=self._tag("well_host"))
            dpg.bind_item_theme(well_host, layout.node_body_theme())
            layout.list_well(
                well_host,
                self._tag("ticket_scroll"),
                self._max_depth,
                scope=layout.LayoutScope(),
            )
            dpg.configure_item(self._tag("ticket_scroll"), no_scrollbar=True)
            mux = layout.cable_mux(
                parent,
                self._tag("mux"),
                _OUTPUTS,
                role="out",
                node="IssueSelector",
                selected=self._saved_mode(),
                parameter=PARAM_MUX,
                node_tag=parent,
                scope=self._layout,
            )
            self._seat_mux(mux)

        # Below the ring. The three mode pins are the ring; this one fires
        # after a press that actually sent.
        when_out = add_when_pin(
            tag_prefix,
            role="out",
            node="IssueSelector",
            caption="",
        )
        self._seat_when_out(when_out)

        dpg.set_item_user_data(parent, self._attach())
        self._cable_signature = (
            self._mode_name(),
            self._repo_connected(),
            self._cabled_target(),
        )
        self._sync_status_tips()
        self._apply_layout()
        self._paint_connection()
        self._start_services()
        _LIVE[tag_prefix] = self

    def _seat_mux(self, mux: str) -> None:
        """Park the ring on the label row and drop the attribute it leaves."""
        hover = f"{mux}::hover"
        band = self._tag("band")
        if dpg.does_item_exist(hover) and dpg.does_item_exist(band):
            dpg.move_item(hover, parent=band)
        tip = f"{mux}::tip"
        if dpg.does_item_exist(tip) and dpg.does_item_exist(hover):
            dpg.move_item(tip, parent=hover)
        # A hidden attribute still takes a row under the list.
        attr = f"{mux}::attr"
        if dpg.does_item_exist(attr):
            dpg.delete_item(attr)
        # Pins are created before this runs. cable_mux leaves them in place
        # and would have added a name on the left of a fresh pin.
        for name, _kind in _OUTPUTS:
            label = f"{pin_tag(self._root_tag, name, 'out')}::label"
            if dpg.does_item_exist(label):
                dpg.configure_item(label, show=False)

    def _seat_output_pin(self, pin: str, tip: str, *, slot: bool) -> None:
        """Hide the bare spacer, then the tooltip, so the tooltip follows the pin."""
        hide_pin_spacers(pin)
        if slot:
            self._open_pin_slot(pin)
        layout.tooltip(pin, tip)

    def _open_pin_slot(self, pin: str) -> None:
        """A band under a bare pin so it does not share a point with the next one.

        A spacer publishes no rect, so the row would not hold its place in the
        layout check. The drawlist is the band.
        """
        slot = f"{pin}::slot"
        dpg.add_drawlist(parent=pin, tag=slot, width=1, height=_PIN_SLOT)
        self._layout.record(slot, 1, _PIN_SLOT)

    def _seat_when_out(self, pin: str) -> None:
        """WHEN out sits under the ring. A label would land on the left."""
        hide_pin_spacers(pin)
        label = f"{pin}::label"
        if dpg.does_item_exist(label):
            dpg.configure_item(label, show=False)
        if dpg.does_item_exist(pin):
            self._open_pin_slot(pin)
            layout.tooltip(pin, "fires after a ticket is sent")

    def _on_label_changed(self, sender, app_data, user_data=None) -> None:
        """Remember the label. The next poll input fetches that queue."""
        _ = sender, user_data
        chosen = (app_data or "").strip() or DEFAULT_LABEL
        with self._state_lock:
            self._label = chosen
        self._clear_rows()
        self._set_status(self._resting_line(), MUTED)

    def _saved_mode(self) -> str:
        raw = (self._values.get(PARAM_MUX) or "").strip().lower()
        if raw in _MODE_LABEL:
            return raw
        return "work_order"

    def _mux_tag(self) -> str:
        return self._tag("mux")

    def _mode_name(self) -> str:
        selected = layout.mux_selected(self._mux_tag())
        if selected is None:
            return self._saved_mode()
        name = selected[0]
        return name if name in _MODE_LABEL else "work_order"

    def _mode_label(self) -> str:
        return _MODE_LABEL[self._mode_name()]

    def _repo_connected(self) -> bool:
        """True when a repo URL is on the cable, or already copied onto the board."""
        if current_graph() is None:
            return bool((self._current_repo_url or "").strip())
        return bool((connected_repo(self._root_tag) or "").strip())

    def _cabled_target(self) -> str:
        """The TARGET cable's branch, or empty when that pin is open or blank."""
        if current_graph() is None:
            return ""
        return (connected_target(self._root_tag) or "").strip()

    def _resting_line(self) -> str:
        """The mode, and the input a row press still needs."""
        label = self._mode_label()
        if not self._repo_connected():
            return f"{label} mode · needs REPO"
        if self._mode_name() == "work_order":
            target = self._cabled_target()
            if target:
                return f"{label} mode · {target}"
            return f"{label} mode · factory picks the branch"
        return f"{label} mode"

    def _present(self, text: str) -> str:
        """Put the live mode on a status line that does not name one yet."""
        if text in ("Idle", "No Git connection"):
            return self._resting_line()
        head = f"{self._mode_label()} mode"
        if text.startswith(head):
            return text
        return f"{head} · {text}"

    def _mux_tip(self) -> str:
        """The live output, and that a click steps the ring."""
        return f"{self._resting_line()} · click switches"

    def _sync_status_tips(self) -> None:
        """Mode status hovers the ring. A poll or a dispatch follows the lamp legend."""
        set_mux_tooltip(self._mux_tag(), self._mux_tip())
        hover = f"{self._tag('conn_light_dl')}::hover"
        if not dpg.does_item_exist(hover):
            return
        tip = CONNECTION_LAMP_TIP
        if not self._status_resting:
            tag = self._tag("status_text")
            status = ""
            if dpg.does_item_exist(tag):
                status = str(dpg.get_value(tag) or "").strip()
            if status:
                tip = f"{CONNECTION_LAMP_TIP} · {status}"
        layout.set_tooltip(hover, tip)

    def _set_status(self, text: str, color: tuple[int, int, int, int]) -> None:
        shown = self._present(text)
        self._status_resting = shown == self._resting_line()
        super()._set_status(shown, color)
        self._sync_status_tips()

    def _clear_board(self) -> None:
        self._clear_rows()
        self._conn_phase = "off"
        self._paint_connection()
        self._set_status(self._resting_line(), MUTED)

    def poll_remote(self) -> None:
        """POLL_REMOTE. The lamp pulses blue until this fetch lands."""
        super().poll_remote()
        url = (self._current_repo_url or "").strip()
        self._conn_phase = "connecting" if url else "off"
        self._paint_connection()

    def _phase_for(self, text: str, color: tuple[int, int, int, int]) -> str:
        """What a fetch result means for the connection lamp."""
        if text == "No Git connection":
            return "off"
        if color == STATUS_OK:
            return "connected"
        if color == STATUS_FAIL:
            return "error"
        return self._conn_phase

    def _set_conn_light(self, color: tuple[int, int, int, int]) -> None:
        """The status line keeps its own color. The lamp follows the remote."""
        _ = color
        self._paint_connection()

    def _paint_connection(self) -> None:
        if not self._face:
            return
        phase = self._conn_phase
        if phase == "connecting":
            canonical = STATUS_PENDING
            shown = connecting_lamp(time.monotonic())
        elif phase == "connected":
            canonical = shown = STATUS_OK
        elif phase == "error":
            canonical = shown = STATUS_FAIL
        else:
            # No poll yet, or no repo. Red, so the lamp is on the node.
            canonical = shown = STATUS_FAIL
        tag = self._tag("conn_light")
        if not dpg.does_item_exist(tag):
            return
        dpg.configure_item(tag, fill=shown, color=shown)
        dpg.set_item_user_data(tag, canonical)

    def _on_frame(self) -> None:
        super()._on_frame()
        self._follow_cables()
        if self._conn_phase == "connecting":
            self._paint_connection()

    def _follow_cables(self) -> None:
        """Restate the mode when the ring moves, or when the line is still the mode explanation."""
        signature = (self._mode_name(), self._repo_connected(), self._cabled_target())
        if signature == self._cable_signature:
            return
        previous = self._cable_signature
        self._cable_signature = signature
        mode_changed = previous is None or previous[0] != signature[0]
        if mode_changed or self._status_resting:
            self._set_status(self._resting_line(), MUTED)

    def list_tickets(self) -> list[dict[str, str]]:
        """Tickets on the board. ``id`` is what SEND_TICKETS takes."""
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

    def send_tickets(self, ticket_id: object) -> bool:
        """Act on one id from LIST_TICKETS. Same path as the row button."""
        issue_id = row_id(ticket_id)
        if issue_id is None or issue_id not in self._rows:
            return False
        return self._press(issue_id)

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
                self._conn_phase = self._phase_for(msg[1], msg[2])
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

    def _ticket_tip(self, ticket: IssueTicket) -> str:
        """The issue name. A failed run adds the reason. There is no lamp."""
        name = ticket.name or ""
        if not ticket.failed:
            return name
        reason = ticket.reason or "agent failed"
        return f"{name}\n{reason}" if name else reason

    def _fit_row_widths(self) -> None:
        """The ticket is the body alone."""
        flex = layout.fitted_flex_width((), layout.W_XL, self._zoom)
        for ticket_id in self._rows:
            btn = self._tag(f"ticket_btn_{ticket_id}")
            if dpg.does_item_exist(btn):
                dpg.configure_item(btn, width=flex)

    def _add_ticket_row(self, ticket: IssueTicket) -> None:
        parent = self._tag("ticket_scroll")
        if not dpg.does_item_exist(parent):
            return
        scope = layout.LayoutScope()
        layout.list_row(
            parent,
            self._tag(f"ticket_row_{ticket.id}"),
            [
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
        dpg.bind_item_theme(btn, row_theme("IssueSelector"))
        self._add_tip(btn, self._ticket_tip(ticket))
        # Hidden marker so a test can see a failed run. The row has no lamp.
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

    def _paint_ticket(self, ticket: IssueTicket) -> None:
        self._label_row(ticket)
        self._set_tip(self._tag(f"ticket_btn_{ticket.id}"), self._ticket_tip(ticket))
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
        self._press(user_data)

    def _press_repo(self, ticket: IssueTicket) -> str:
        """Repo URL for this press. A live graph requires the REPO cable."""
        if current_graph() is None:
            with self._state_lock:
                fallback = self._current_repo_url
            return (ticket.url or fallback or "").strip()
        return (connected_repo(self._root_tag) or "").strip()

    def _ref_for(self) -> str:
        """The cabled TARGET, or empty when that pin is open or blank.

        A missing or blank TARGET is not filled from the repository's default
        branch. The work hash then omits ``ref``, and the factory chooses the
        base branch.
        """
        return self._cabled_target()

    def _issue_command(self, ticket: IssueTicket) -> str:
        title = (ticket.name or "").strip()
        body = (ticket.body or "").strip()
        if title and body:
            return f"{title}\n\n{body}"
        return title or body

    def _press(self, issue_id: int) -> bool:
        """One row press in the live mode. True when that action landed."""
        ticket = self._rows.get(issue_id)
        if ticket is None:
            return False
        if not self._press_repo(ticket):
            self._set_status(self._resting_line(), STATUS_WARN)
            return False
        mode = self._mode_name()
        if mode == "command":
            landed = self._broadcast_issue_command(ticket)
        elif mode == "target":
            landed = self._broadcast_issue_target(ticket)
        else:
            landed = self._dispatch_work(ticket, issue_id)
        # After the mode's output. A downstream stage then already holds the
        # order, or receives it inside the window a WHEN opens.
        if landed:
            emit_when(self._root_tag)
        return landed

    def _broadcast_issue_command(self, ticket: IssueTicket) -> bool:
        """COMMAND mode. The issue text leaves on the command pin. No claim."""
        broadcast_command(self._root_tag, self._issue_command(ticket))
        self._set_status(f"sent #{ticket.id}", STATUS_OK)
        return True

    def _broadcast_issue_target(self, ticket: IssueTicket) -> bool:
        """TARGET mode. The issue reference leaves on the target pin. No claim."""
        broadcast_target(self._root_tag, f"#{ticket.id}")
        self._set_status(f"sent #{ticket.id}", STATUS_OK)
        return True

    def _dispatch_work(self, ticket: IssueTicket, issue_id: int) -> bool:
        repo_url = self._press_repo(ticket)
        parsed = parse_github_repo(repo_url)
        if parsed:
            owner, repo = parsed
            repo_url = normalize_repo_url(repo_url, owner, repo)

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
        ref = self._ref_for()
        if ref:
            contract["ref"] = ref

        if self._redis is None:
            self._connect_redis()

        if self._redis is None:
            log_fe_error(
                "IssueSelector",
                "Redis unavailable — could not dispatch",
                instance=self._root_tag,
            )
            self._set_status("Redis unavailable — could not dispatch", STATUS_FAIL)
            return False

        try:
            order_ids = dispatch_to_connected_inputs(
                self._redis, self._root_tag, contract, pin="work_order"
            )
            self._remember_orders(order_ids)
        except WorkUndelivered as exc:
            # Orders that did reach a listener still hold the ticket.
            self._remember_orders(exc.delivered)
            message = f"Not delivered #{issue_id}: {exc}"
            log_fe_error("IssueSelector", message, exc, instance=self._root_tag)
            self._set_status(message, STATUS_FAIL)
            if exc.delivered:
                self._drop_row(issue_id)
                self._apply_layout()
                return True
            return False
        except WorkUnrouted:
            log_fe_error("IssueSelector", "no WORK_ORDER input", instance=self._root_tag)
            self._set_status("no WORK_ORDER input", STATUS_FAIL)
            return False
        except ValueError as exc:
            log_fe_error(
                "IssueSelector",
                f"Cannot dispatch #{issue_id}: {exc}",
                exc,
                instance=self._root_tag,
            )
            self._set_status(f"Cannot dispatch #{issue_id}: {exc}", STATUS_FAIL)
            return False
        except redis.RedisError as exc:
            log_fe_error(
                "IssueSelector",
                f"Redis publish failed: {exc}",
                exc,
                instance=self._root_tag,
            )
            self._set_status(f"Redis publish failed: {exc}", STATUS_FAIL)
            self._redis = None
            return False

        note = f"Dispatched #{issue_id} → {len(order_ids)} WORK"
        self._drop_row(issue_id)
        self._apply_layout()
        self._set_status(note, STATUS_PENDING)
        return True


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    """Module-level builder for FeSpec / SamDesk graph hosting."""
    IssueSelector(parameters).build_ui(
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


def send_tickets(tag_prefix: str, ticket_id: object) -> bool:
    """SEND_TICKETS. Act on ``ticket_id`` the way the row button does."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.send_tickets(ticket_id)


def change_target_label(tag_prefix: str, label: str) -> bool:
    """CHANGE_TARGET_LABEL. Point the board at ``label``. The next poll fetches it."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.change_target_label(label)


def read_parameters(tag_prefix: str) -> dict[str, str]:
    """Current parameter values of the instance hosted under ``tag_prefix``.

    Reads the widgets rather than the instance's own fields, so what the graph
    captures is what the operator can see. The repo URL is not a parameter;
    it arrives on the REPO input. ``MAX_DEPTH`` is Merge Resolver's cap: how many
    rows the queue shows before it scrolls (default 2, limit 20). ``MUX`` is
    the live output (``work_order``, ``command``, or ``target``).
    """
    label_tag = f"{tag_prefix}::label_combo"
    depth_tag = f"{tag_prefix}::max_depth"
    if not dpg.does_item_exist(label_tag) or not dpg.does_item_exist(depth_tag):
        return {}
    label = (dpg.get_value(label_tag) or "").strip()
    values = {
        PARAM_ISSUE_LABEL: label or DEFAULT_LABEL,
        PARAM_MAX_DEPTH: str(clamp_depth(dpg.get_value(depth_tag))),
    }
    values.update(layout.mux_parameters(f"{tag_prefix}::mux"))
    values.setdefault(PARAM_MUX, "work_order")
    return values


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
        "Issue Selector FE is graph-hosted. Drop it from the SamDesk Catalog."
    )


if __name__ == "__main__":
    main()
