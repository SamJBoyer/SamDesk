"""Issue Selector view: the status lamp, the label row, the output ring, and the ticket well.

Logic lives in ``issue_selector_model``: the labeled issues, the claims, the
live ring position, the status text, and the press (WORK hash, COMMAND or
TARGET, then WHEN). The view renders the model's state and forwards input: a
row press sends ``SEND_TICKETS``, the label combo ``CHANGE_TARGET_LABEL``, the
depth field ``set_max_depth``, and a ring step (after the canvas cut its
cables) ``set_mode``. The pulsing of the lamp while a poll runs is view-only
motion.
"""

from __future__ import annotations

import queue
from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts.chrome import (
    CONNECTION_LAMP_TIP,
    MUTED,
    STATUS_FAIL,
    STATUS_OK,
)
from samdesk_contracts.human_gate import (  # noqa: F401 - the model's GitHub reads resolve here first
    check_repo,
    list_labeled_issues,
    list_repo_labels,
    normalize_repo_url,
    parse_github_repo,
)
from samdesk_contracts.supervisor_client import redis_connect  # noqa: F401 - an io name
from samdesk_contracts.wire.claims import (  # noqa: F401 - re-exported for older callers
    CLAIMED,
    FAILED,
    SESSION_CLAIM_TTL_SEC,
    SessionOrders,
    issue_claims,
)
from samdesk_ui import layout
from samdesk_ui.board import (
    PollBoard,
    clamp_depth,
    hide_pin_spacers,
    row_theme,
)
from samdesk_ui.cables import (  # noqa: F401 - dispatch resolves here (tests patch it)
    add_command_pin,
    add_repo_pin,
    add_target_pin,
    add_when_pin,
    add_work_order_pin,
    cable_field,
    connected_repo,
    connected_target,
    dispatch_to_connected_inputs,
    pin_tag,
)
from samdesk_ui.mux import MUX, mux_select, mux_selected, set_mux_tooltip

from issue_selector_model import (  # noqa: F401 - re-exported for older callers and tests
    DEFAULT_LABEL,
    MODE_LABEL,
    OUTPUTS,
    PARAM_ISSUE_LABEL,
    PARAM_MAX_DEPTH,
    PARAM_MUX,
    IssueSelectorModel,
    IssueTicket,
)

_OUTPUTS = OUTPUTS
_MODE_LABEL = MODE_LABEL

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


def _target_text(seated: object) -> str:
    """Branch from ``ref``, or ``#N`` from ``issue``. A bare string is kept."""
    if isinstance(seated, dict):
        ref = str(seated.get("ref") or "").strip()
        if ref:
            return ref
        issue = str(seated.get("issue") or "").strip().lstrip("#")
        return f"#{issue}" if issue else ""
    return str(seated or "").strip()


class IssueSelector(PollBoard):
    NODE = "IssueSelector"
    WELL = "ticket_scroll"
    ROW_GROUP = "ticket_row_{}"
    ROW_BUTTON = "ticket_btn_{}"
    live = _LIVE
    model_class = IssueSelectorModel
    MODEL_FIELDS = (
        "_rows",
        "_label",
        "_labels_for",
        "_sessions",
        "_session_orders",
        "_status_resting",
        "_cable_signature",
    )
    MODEL_METHODS = (
        "_fetch_labeled",
        "_live_session_orders",
        "_remember_orders",
        "_resting_line",
        "_present",
        "_phase_for",
        "_mode_label",
        "_sync_tickets",
    )

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        self._drawn_labels: Optional[tuple[list[str], str]] = None

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        """Fill the hosted node with the ticket board."""
        self._begin_build(tag_prefix)
        _ = width, height
        state = self.state()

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

        repo_pin = add_repo_pin(tag_prefix, role="in", node="IssueSelector", caption="")
        hide_pin_spacers(repo_pin)
        layout.tooltip(repo_pin, "repo input")

        # Under the status row.
        work_out = add_work_order_pin(tag_prefix, role="out", node="IssueSelector", caption="")
        self._seat_output_pin(work_out, "work order — the issue, on the target branch", slot=True)

        target_pin = add_target_pin(tag_prefix, role="in", node="IssueSelector", caption="")
        hide_pin_spacers(target_pin)
        layout.tooltip(target_pin, "target input — branch a work order acts on")

        # Between the controls and the list.
        command_out = add_command_pin(tag_prefix, role="out", node="IssueSelector", caption="")
        self._seat_output_pin(command_out, "command — the issue title and body", slot=True)

        # The list rides on this pin, so the quad sits on the list.
        target_out = add_target_pin(tag_prefix, role="out", node="IssueSelector", caption="")
        self._seat_output_pin(target_out, "target — the issue reference", slot=False)

        label = str(state["label"])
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
                    str(state["status"]),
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
                            "items": [label],
                            "default_value": label,
                            "callback": self._on_label_changed,
                            "tooltip": "target label",
                        },
                    ),
                    (
                        "int",
                        layout.W_XS,
                        self._tag("max_depth"),
                        {
                            "default_value": int(state["max_depth"]),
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
                int(state["max_depth"]),
                scope=layout.LayoutScope(),
            )
            dpg.configure_item(self._tag("ticket_scroll"), no_scrollbar=True)
            mux = layout.cable_mux(
                parent,
                self._tag("mux"),
                _OUTPUTS,
                role="out",
                node="IssueSelector",
                selected=str(state["mode"]),
                parameter=PARAM_MUX,
                node_tag=parent,
                scope=self._layout,
                on_change=self._on_mux_changed,
            )
            self._seat_mux(mux)

        # Below the ring. The three mode pins are the ring; this one fires
        # after a press that actually sent.
        when_out = add_when_pin(tag_prefix, role="out", node="IssueSelector", caption="")
        self._seat_when_out(when_out)
        self._finish_build(parent)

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

    # --- input ------------------------------------------------------------------

    def _on_label_changed(self, sender, app_data, user_data=None) -> None:
        """Track another label. The next poll input fetches that queue."""
        _ = sender, user_data
        self.request("CHANGE_TARGET_LABEL", label=str(app_data or "").strip() or DEFAULT_LABEL)

    def _on_mux_changed(self, name: str) -> None:
        """The ring stepped and the canvas cut its cables. The model owns the live position."""
        self.request("set_mode", mode=str(name))

    def _on_ticket_pressed(self, sender, app_data, user_data: int) -> None:
        _ = sender, app_data
        self.send_tickets(user_data)

    def _mux_tag(self) -> str:
        return self._tag("mux")

    def _mode_name(self) -> str:
        return str(self.model._mode)

    def _saved_mode(self) -> str:
        return str(self.model._mode)

    def _repo_connected(self) -> bool:
        return bool(cable_field(connected_repo(self._root_tag), "repo_url") or (self._current_repo_url or "").strip())

    def _cabled_target(self) -> str:
        cabled = _target_text(connected_target(self._root_tag))
        return cabled or str(self.model._target or "")

    # --- public calls (the module functions below forward here) ------------------

    def list_tickets(self) -> list[dict[str, str]]:
        """LIST_TICKETS on the hosted model."""
        return list(self.request("LIST_TICKETS"))

    def send_tickets(self, ticket_id: object) -> bool:
        """SEND_TICKETS on the hosted model: the row press."""
        self._before_press()
        return bool(self.request("SEND_TICKETS", ticket_id=str(ticket_id)))

    def change_target_label(self, label: str) -> bool:
        """CHANGE_TARGET_LABEL on the hosted model; the combo shows it at once."""
        chosen = str(label or "").strip() or DEFAULT_LABEL
        landed = bool(self.request("CHANGE_TARGET_LABEL", label=chosen))
        self._show_labels(self.state())
        return landed

    # --- older seams ---------------------------------------------------------------

    def _set_label_items(self, labels: list[str]) -> None:
        self.hosted.poke(lambda model: model._set_labels(labels))

    def _clear_board(self) -> None:
        self._clear_rows()
        self._conn_phase = "off"
        self._set_status(self._resting_line(), MUTED)

    def _drain_ui_queue(self) -> None:
        """Previews and older tests feed the old queue; each message reaches the model."""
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
                if len(msg) > 3:
                    self._labels_for = str(msg[3])
            elif kind == "sync":
                fetched_for = msg[2] if len(msg) > 2 else None
                if not self._accepts_repo(fetched_for):
                    continue
                self._sync_tickets(msg[1])
            else:
                self.hosted.poke(lambda model, msg=msg: model._apply(msg))

    # --- rendering -----------------------------------------------------------------

    def _render_board(self, state: dict[str, Any]) -> None:
        self._paint_status(str(state.get("status") or ""), state.get("tone"))
        hover = f"{self._tag('conn_light_dl')}::hover"
        if dpg.does_item_exist(hover):
            layout.set_tooltip(hover, str(state.get("lamp_tip") or CONNECTION_LAMP_TIP))
        mode = str(state.get("mode") or "work_order")
        selected = mux_selected(self._mux_tag())
        if selected is not None and selected[0] != mode:
            mux_select(self._mux_tag(), mode)
        set_mux_tooltip(self._mux_tag(), str(state.get("mux_tip") or ""))
        self._show_labels(state)
        self._render_rows(list(state.get("rows") or ()))

    def _show_labels(self, state: Mapping[str, Any]) -> None:
        tag = self._tag("label_combo")
        if not dpg.does_item_exist(tag):
            return
        items = [str(name) for name in state.get("labels") or ()]
        label = str(state.get("label") or DEFAULT_LABEL)
        if (items, label) == self._drawn_labels and dpg.get_value(tag) == label:
            return
        self._drawn_labels = (items, label)
        dpg.configure_item(tag, items=items)
        dpg.set_value(tag, label)

    def _add_row(self, row: dict[str, Any]) -> None:
        parent = self._tag("ticket_scroll")
        if not dpg.does_item_exist(parent):
            return
        key = row["key"]
        scope = layout.LayoutScope()
        layout.list_row(
            parent,
            self._tag(f"ticket_row_{key}"),
            [
                (
                    "button",
                    layout.FLEX,
                    self._tag(f"ticket_btn_{key}"),
                    {
                        "label": "",
                        "callback": self._on_ticket_pressed,
                        "user_data": key,
                    },
                ),
            ],
            scope=scope,
        )
        btn = self._tag(f"ticket_btn_{key}")
        dpg.bind_item_theme(btn, row_theme("IssueSelector"))
        self._add_tip(btn, str(row.get("tip") or ""))
        self._row_layouts[key] = scope
        self._mark_failed(row)

    def _update_row(self, row: dict[str, Any], previous: dict[str, Any]) -> None:
        key = row["key"]
        if (row.get("failed"), row.get("reason")) != (previous.get("failed"), previous.get("reason")):
            self._drop_row(key)
            self._drawn[key] = row
            self._add_row(row)
            if self._zoom != 1.0 and key in self._row_layouts:
                self._row_layouts[key].apply_zoom(self._zoom)
            return
        self._set_tip(self._tag(f"ticket_btn_{key}"), str(row.get("tip") or ""))
        self._mark_failed(row)

    def _mark_failed(self, row: Mapping[str, Any]) -> None:
        """A hidden marker so a test can see a failed run. The row has no lamp."""
        key = row["key"]
        fail_tag = self._tag(f"ticket_fail_{key}")
        row_tag = self._tag(f"ticket_row_{key}")
        if row.get("failed"):
            if not dpg.does_item_exist(fail_tag) and dpg.does_item_exist(row_tag):
                dpg.add_text("", parent=row_tag, tag=fail_tag, show=False)
        elif dpg.does_item_exist(fail_tag):
            dpg.delete_item(fail_tag)

    def _paint_ticket(self, ticket: IssueTicket) -> None:
        """Older name: redraw the row of ``ticket`` from the model."""
        self.render(self.state())

    def _sync_status_tips(self) -> None:
        self.render(self.state())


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

    The model's parameters, after any edit the widgets hold that no callback
    carried yet (a tool's ``set_value``). The repo URL is not a parameter; it
    arrives on the REPO input. ``MAX_DEPTH`` is Merge Resolver's cap: how many
    rows the queue shows before it scrolls (default 2, limit 20). ``MUX`` is
    the live output (``work_order``, ``command``, or ``target``).
    """
    node = _LIVE.get(tag_prefix)
    label_tag = f"{tag_prefix}::label_combo"
    depth_tag = f"{tag_prefix}::max_depth"
    if node is None or not dpg.does_item_exist(label_tag) or not dpg.does_item_exist(depth_tag):
        return {}
    label = str(dpg.get_value(label_tag) or "").strip() or DEFAULT_LABEL
    if label != node.model._label:
        node.request("CHANGE_TARGET_LABEL", label=label)
    node._sync_depth_widget()
    selected = mux_selected(f"{tag_prefix}::mux")
    if selected is not None and selected[0] != node.model._mode:
        node.request("set_mode", mode=selected[0])
    values = node.hosted.parameters()
    values[PARAM_MAX_DEPTH] = str(clamp_depth(values.get(PARAM_MAX_DEPTH)))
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
        node._ui_queue.put(("status", f"Connected — {len(rows)} {label} issue(s)", STATUS_OK))
        node._ui_queue.put(("sync", list(rows)))

    depth = max(DEFAULT_DEPTH, len(rows))
    return {"parameters": {PARAM_MAX_DEPTH: str(depth)}, "feed": feed}


def main() -> None:
    raise SystemExit(
        "Issue Selector FE is graph-hosted. Drop it from the SamDesk Catalog."
    )


if __name__ == "__main__":
    main()
