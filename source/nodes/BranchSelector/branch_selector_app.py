"""Branch Selector — the repo's branches, filtered by open pull requests.

PR off lists every branch. PR on lists branches with an open pull. Green keeps
the mergeable ones, Red the conflicting ones, and a pull GitHub has not scored
shows only when neither of those is checked. A row broadcasts the branch name
on TARGET, then fires WHEN once.
"""

from __future__ import annotations

import hashlib
import queue
import re
import time
from dataclasses import dataclass
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import log_fe_error
from samdesk_ui import layout
from samdesk_ui.board import (
    PollBoard,
    clamp_depth,
    hide_pin_spacers,
    plural,
    row_theme,
)
from samdesk_ui.cables import (
    add_repo_pin,
    add_target_pin,
    add_when_pin,
    broadcast_target,
    emit_when,
)
from samdesk_contracts.chrome import (
    BUTTON,
    CONNECTION_LAMP_TIP,
    MUTED,
    PAPER,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
    connecting_lamp,
    mix_rgba,
)
from samdesk_contracts.human_gate import list_branches, list_open_prs, parse_github_repo

# Graph parameters this node recognizes; declared in parameters.yaml.
PARAM_PR = "PR"
PARAM_GREEN = "GREEN"
PARAM_RED = "RED"
PARAM_MAX_DEPTH = "MAX_DEPTH"

ROW_H = layout.ROW_H
DEFAULT_DEPTH = 2
MAX_DEPTH_LIMIT = 20
DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    3 * ROW_H + layout.well_height(DEFAULT_DEPTH) + 4 * layout.ITEM_SPACING[1]
)

_LIVE: dict[str, "BranchSelector"] = {}


def _flag(value: object) -> bool:
    """A checkbox parameter. ``1`` / ``true`` / ``yes`` / ``on``, or a real bool."""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class BranchRow:
    """One branch on the board. ``pr`` is None when the branch has no open pull."""

    branch: str
    pr: Optional[int] = None
    mergeable: Optional[bool] = None

    @property
    def token(self) -> str:
        """A tag-safe id. The branch name itself can contain ``/``."""
        slug = re.sub(r"[^A-Za-z0-9]+", "_", self.branch).strip("_").lower() or "branch"
        digest = hashlib.sha1(self.branch.encode("utf-8")).hexdigest()[:8]
        return f"{slug[:24]}_{digest}"


def _selected(
    branches: list[str],
    pulls: Mapping[str, tuple[int, Optional[bool]]],
    *,
    pr: bool,
    green: bool,
    red: bool,
) -> list[BranchRow]:
    """Rows for these boxes.

    ``pulls`` maps a head branch to ``(number, mergeable)``. ``mergeable`` is
    True, False, or None while GitHub is still scoring. With PR off, Green and
    Red are ignored. With PR on and neither of them checked, every open pull
    is shown, including the unscored ones. With either checked, an unscored
    pull stays off.
    """
    ordered: list[str] = []
    seen: set[str] = set()
    for name in list(branches) + list(pulls):
        text = str(name or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        ordered.append(text)
    rows: list[BranchRow] = []
    for name in ordered:
        pull = pulls.get(name)
        if not pr:
            if pull is None:
                rows.append(BranchRow(name))
            else:
                number, mergeable = pull
                rows.append(BranchRow(name, number, mergeable))
            continue
        if pull is None:
            continue
        number, mergeable = pull
        if not green and not red:
            rows.append(BranchRow(name, number, mergeable))
            continue
        if mergeable is True and green:
            rows.append(BranchRow(name, number, True))
        elif mergeable is False and red:
            rows.append(BranchRow(name, number, False))
    return rows


def _read_result(result: object) -> tuple[bool, object, str, bool, bool, str]:
    """``(ok, payload, error, rate_limited, not_modified, etag)``."""
    seq = result if isinstance(result, tuple) else ()
    ok = bool(seq[0]) if seq else False
    payload = seq[1] if len(seq) > 1 else None
    err = str(seq[2]) if len(seq) > 2 and seq[2] else ""
    limited = bool(getattr(result, "rate_limited", False)) or "rate limit" in err.lower()
    return (
        ok,
        payload,
        err,
        limited,
        bool(getattr(result, "not_modified", False)),
        str(getattr(result, "etag", "") or ""),
    )


class BranchSelector(PollBoard):
    NODE = "BranchSelector"
    WELL = "branch_scroll"
    ROW_GROUP = "branch_row_{}"
    ROW_BUTTON = "branch_btn_{}"
    live = _LIVE

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        self._pr = _flag(self._values.get(PARAM_PR, ""))
        self._green = _flag(self._values.get(PARAM_GREEN, ""))
        self._red = _flag(self._values.get(PARAM_RED, ""))
        self._branches: list[str] = []
        self._pulls: dict[str, tuple[int, Optional[bool]]] = {}
        self._branch_etag = ""
        self._branch_etag_url = ""
        self._pr_etag = ""
        self._pr_etag_url = ""
        self._connected = False
        self._themes = False
        # Connection lamp: down (red) until a poll, then connecting, connected, or error.
        # ``_lamp_drawn`` stays false until Dear PyGui exists. A headless fetch must not touch it.
        self._conn_phase = "down"
        self._lamp_drawn = False

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        """Fill the hosted node with the branch board."""
        self._root_tag = tag_prefix
        self._lamp_drawn = True
        _ = width, height

        # REPO sits on the status row, WHEN in is parked under the title, and
        # TARGET sits on the filter row. WHEN out sits with the well: the
        # cable list has that pin, beside the TARGET pin the sketch draws.
        repo_pin = add_repo_pin(tag_prefix, role="in", node="BranchSelector", caption="")
        when_in = add_when_pin(
            tag_prefix,
            role="in",
            node="BranchSelector",
            on_pulse=self.poll_remote,
            caption="",
        )
        target_pin = add_target_pin(
            tag_prefix, role="out", node="BranchSelector", caption=""
        )
        when_out = add_when_pin(tag_prefix, role="out", node="BranchSelector", caption="")
        for pin in (repo_pin, when_in, target_pin, when_out):
            hide_pin_spacers(pin)
        self._seat_poll_pin(when_in)
        layout.tooltip(repo_pin, "repo input")
        layout.tooltip(when_in, "poll the remote")
        layout.tooltip(target_pin, "target — the chosen branch")
        layout.tooltip(when_out, "fires after the branch is broadcast")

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
                # The sentence used to sit beside the lamp. The value stays.
                layout.status_line(
                    self._tag("status_row"),
                    self._tag("status_text"),
                    "Idle",
                    color=MUTED,
                    show=False,
                )

            controls = dpg.add_group(parent=target_pin, tag=self._tag("controls"))
            dpg.bind_item_theme(controls, layout.node_body_theme())
            with layout.row(controls, self._tag("filter_row")) as filters:
                # Boxes, not DPG checkboxes: a checkbox label does not double
                # with the node font, so the row would fail the zoom check.
                # These buttons are the PR / Green / Red boxes.
                self._box(filters, "pr_box", "PR", self._on_pr)
                layout.tooltip(self._tag("pr_box"), "only branches with an open pull request")
                self._box(filters, "green_box", "Green", self._on_green)
                layout.tooltip(self._tag("green_box"), "open pulls GitHub can merge")
                self._box(filters, "red_box", "Red", self._on_red)
                layout.tooltip(self._tag("red_box"), "open pulls with conflicts")
                dpg.add_text("max depth", parent=filters, tag=self._tag("depth_label"), color=MUTED)
                layout.int_input(
                    filters,
                    self._tag("max_depth"),
                    layout.W_XS,
                    tooltip="max depth — rows the board shows before it scrolls",
                    scope=self._layout,
                    default_value=self._max_depth,
                    min_value=1,
                    max_value=MAX_DEPTH_LIMIT,
                    min_clamped=True,
                    max_clamped=True,
                    callback=self._on_depth_changed,
                )

            body = dpg.add_group(parent=when_out)
            dpg.bind_item_theme(body, layout.node_body_theme())
            layout.list_well(
                body,
                self._tag("branch_scroll"),
                self._max_depth,
                scope=layout.LayoutScope(),
            )
            dpg.configure_item(self._tag("branch_scroll"), no_scrollbar=True)

        dpg.set_item_user_data(parent, self._attach())
        self._paint_boxes()
        self._apply_layout()
        self._paint_connection()
        self._start_services()
        _LIVE[tag_prefix] = self

    def _box(self, parent: str, suffix: str, label: str, callback) -> None:
        """One filter box. Width follows the label and is recorded for zoom."""
        tag = self._tag(suffix)
        width = layout.measure_label_width(label)
        layout.mark_label_width(tag)
        dpg.add_button(
            parent=parent,
            tag=tag,
            label=label,
            width=width,
            height=layout.ROW_H,
            callback=callback,
        )
        self._layout.record(tag, width, layout.ROW_H)

    def _box_themes(self) -> dict[str, str]:
        """Idle, and one lit face per box so a check is visible."""
        names = ("box_off", "box_pr", "box_green", "box_red")
        tags = {name: self._tag(name) for name in names}
        if dpg.does_item_exist(tags["box_off"]):
            return tags
        self._themes = True
        faces = {
            "box_off": BUTTON,
            "box_pr": mix_rgba(BUTTON, PAPER, 0.42),
            "box_green": mix_rgba(BUTTON, STATUS_OK, 0.62),
            "box_red": mix_rgba(BUTTON, STATUS_FAIL, 0.62),
        }
        for name, face in faces.items():
            with dpg.theme(tag=tags[name]):
                with dpg.theme_component(dpg.mvButton):
                    dpg.add_theme_color(dpg.mvThemeCol_Button, face)
                    dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, face)
                    dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, face)
        return tags

    def shutdown(self) -> None:
        # Headless tests construct the node and shut it down with no Dear PyGui
        # context. Touching the context then segfaults, so themes are deleted
        # only after this instance created them.
        if self._themes:
            for suffix in ("box_off", "box_pr", "box_green", "box_red"):
                tag = self._tag(suffix)
                if dpg.does_item_exist(tag):
                    dpg.delete_item(tag)
        super().shutdown()

    def _clear_board(self) -> None:
        with self._state_lock:
            self._branches = []
            self._pulls = {}
            self._branch_etag = ""
            self._branch_etag_url = ""
            self._pr_etag = ""
            self._pr_etag_url = ""
        self._connected = False
        self._conn_phase = "down"
        super()._clear_board()

    def poll_remote(self) -> None:
        """POLL_REMOTE. The lamp pulses blue until this fetch lands."""
        super().poll_remote()
        url = (self._current_repo_url or "").strip()
        self._conn_phase = "connecting" if url else "down"
        self._paint_connection()

    def _set_conn_light(self, color: tuple[int, int, int, int]) -> None:
        """The status line keeps its own color. The lamp follows the remote."""
        _ = color
        self._paint_connection()

    def _paint_connection(self) -> None:
        if not self._lamp_drawn:
            return
        phase = self._conn_phase
        if phase == "connecting":
            canonical = STATUS_PENDING
            shown = connecting_lamp(time.monotonic())
        elif phase == "connected":
            canonical = shown = STATUS_OK
        else:
            canonical = shown = STATUS_FAIL
        tag = self._tag("conn_light")
        if not dpg.does_item_exist(tag):
            return
        dpg.configure_item(tag, fill=shown, color=shown)
        dpg.set_item_user_data(tag, canonical)

    def _on_frame(self) -> None:
        super()._on_frame()
        if self._conn_phase == "connecting":
            self._paint_connection()

    def _visible(self) -> list[BranchRow]:
        with self._state_lock:
            branches = list(self._branches)
            pulls = dict(self._pulls)
        return _selected(branches, pulls, pr=self._pr, green=self._green, red=self._red)

    def _connected_line(self) -> str:
        return f"Connected — {plural(len(self._visible()), 'branch')}"

    def list_tickets(self) -> list[dict[str, object]]:
        """Branches on the board. ``id`` is the branch name."""
        return [
            {
                "id": row.branch,
                "branch": row.branch,
                "pr": row.pr,
                "mergeable": row.mergeable,
            }
            for row in self._visible()
        ]

    def set_pr_box(self, value: object) -> bool:
        """Check or clear PR. Green and Red follow: disabled while this is off."""
        self._pr = _flag(value)
        self._paint_boxes()
        self._on_filter()
        return True

    def set_green_box(self, value: object) -> bool:
        """Check or clear Green. False while PR is off; the stored check stays."""
        if not self._pr:
            return False
        self._green = _flag(value)
        self._paint_boxes()
        self._on_filter()
        return True

    def set_red_box(self, value: object) -> bool:
        """Check or clear Red. False while PR is off; the stored check stays."""
        if not self._pr:
            return False
        self._red = _flag(value)
        self._paint_boxes()
        self._on_filter()
        return True

    def send_tickets(self, ticket_id: object) -> bool:
        """Broadcast one branch, then fire WHEN. Same path as the row button."""
        wanted = str(ticket_id or "").strip()
        if not wanted or not any(row.branch == wanted for row in self._visible()):
            return False
        broadcast_target(self._root_tag, wanted)
        emit_when(self._root_tag)
        return True

    def _on_pr(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self.set_pr_box(not self._pr if not isinstance(app_data, bool) else app_data)

    def _on_green(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        wanted = not self._green if not isinstance(app_data, bool) else app_data
        self.set_green_box(wanted)

    def _on_red(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        wanted = not self._red if not isinstance(app_data, bool) else app_data
        self.set_red_box(wanted)

    def _paint_boxes(self) -> None:
        if not dpg.does_item_exist(self._tag("pr_box")):
            return
        themes = self._box_themes()
        chosen = {
            "pr_box": themes["box_pr"] if self._pr else themes["box_off"],
            "green_box": themes["box_green"] if self._green else themes["box_off"],
            "red_box": themes["box_red"] if self._red else themes["box_off"],
        }
        enabled = {"pr_box": True, "green_box": self._pr, "red_box": self._pr}
        for suffix, theme in chosen.items():
            tag = self._tag(suffix)
            if not dpg.does_item_exist(tag):
                continue
            dpg.configure_item(tag, enabled=enabled[suffix])
            dpg.bind_item_theme(tag, theme)

    def _on_filter(self) -> None:
        self._show(self._visible())
        if self._connected:
            self._set_status(self._connected_line(), STATUS_OK)

    def _fetch_once(self) -> None:
        with self._state_lock:
            url = self._current_repo_url
            branch_etag = self._branch_etag if self._branch_etag_url == url else ""
            pr_etag = self._pr_etag if self._pr_etag_url == url else ""
            branches = list(self._branches)
            pulls = dict(self._pulls)

        if not url:
            self._ui_queue.put(("down", url))
            return

        parsed = parse_github_repo(url)
        if not parsed:
            self._ui_queue.put(("status", "Unsupported URL", STATUS_FAIL, url))
            return
        owner, repo = parsed

        branch_result = list_branches(owner, repo, if_none_match=branch_etag)
        b_ok, b_payload, b_err, b_limited, b_fresh, b_etag = _read_result(branch_result)
        if b_limited or not (b_ok or b_fresh):
            self._fail(url, b_limited, b_err or "Failed to list branches")
            return

        pr_result = list_open_prs(
            owner, repo, if_none_match=pr_etag, resolve_mergeable=True
        )
        p_ok, p_payload, p_err, p_limited, p_fresh, p_etag = _read_result(pr_result)
        if p_limited or not (p_ok or p_fresh):
            self._fail(url, p_limited, p_err or "Failed to list pull requests")
            return

        if not b_fresh:
            if not isinstance(b_payload, list):
                self._fail(url, False, "Failed to list branches")
                return
            branches = [str(name).strip() for name in b_payload if str(name).strip()]
        if not p_fresh:
            if not isinstance(p_payload, list):
                self._fail(url, False, p_err or "Failed to list pull requests")
                return
            pulls = {}
            for pr in p_payload:
                branch = str(getattr(pr, "branch", "") or "").strip()
                if not branch or branch in pulls:
                    continue
                flag = getattr(pr, "mergeable", None)
                mergeable = flag if flag is True or flag is False else None
                try:
                    number = int(pr.number)
                except (TypeError, ValueError, AttributeError):
                    continue
                pulls[branch] = (number, mergeable)

        with self._state_lock:
            if self._current_repo_url != url:
                return
            self._branches = branches
            self._pulls = pulls
            if b_etag:
                self._branch_etag = b_etag
                self._branch_etag_url = url
            if p_etag:
                self._pr_etag = p_etag
                self._pr_etag_url = url
        self._ui_queue.put(("ready", url))

    def _fail(self, url: str, limited: bool, err: str) -> None:
        if limited:
            log_fe_error(self.NODE, "Rate limit exceeded", instance=self._root_tag)
            self._ui_queue.put(("status", "Rate limit exceeded", STATUS_FAIL, url))
            return
        self._ui_queue.put(("status", err or "Connection failed", STATUS_FAIL, url))

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                msg = self._ui_queue.get_nowait()
            except queue.Empty:
                return
            kind = msg[0]
            fetched = msg[1] if kind in {"ready", "down"} else (msg[3] if len(msg) > 3 else None)
            if not self._accepts_repo(fetched):
                continue
            if kind == "ready":
                self._connected = True
                self._conn_phase = "connected"
                self._on_filter()
            elif kind == "down":
                self._connected = False
                self._conn_phase = "down"
                self._set_status("No Git connection", MUTED)
            elif kind == "status":
                self._connected = False
                self._conn_phase = "error"
                self._set_status(msg[1], msg[2])

    def _show(self, rows: list[BranchRow]) -> None:
        for token in list(self._rows):
            self._drop_row(token)
        for row in rows:
            self._rows[row.token] = row
            self._add_row(row)
        self._apply_layout()
        self._fit_row_widths()
        for row in rows:
            self._label_row(row)

    def _add_row(self, row: BranchRow) -> None:
        parent = self._tag(self.WELL)
        if not dpg.does_item_exist(parent):
            return
        scope = layout.LayoutScope()
        token = row.token
        layout.list_row(
            parent,
            self._tag(f"branch_row_{token}"),
            [
                (
                    "lamp",
                    layout.LAMP,
                    self._tag(f"branch_lamp_{token}"),
                    {
                        "dot": self._tag(f"branch_lamp_dot_{token}"),
                        "color": self._lamp_color(row),
                        "tooltip": self._lamp_tip(row),
                    },
                ),
                (
                    "button",
                    layout.FLEX,
                    self._tag(f"branch_btn_{token}"),
                    {
                        "label": "",
                        "callback": self._on_pressed,
                        "user_data": row.branch,
                    },
                ),
            ],
            scope=scope,
        )
        btn = self._tag(f"branch_btn_{token}")
        dpg.bind_item_theme(btn, row_theme(self.NODE))
        self._add_tip(btn, self._row_tip(row))
        self._row_layouts[token] = scope
        if self._zoom != 1.0:
            scope.apply_zoom(self._zoom)

    def _lamp_color(self, row: BranchRow) -> tuple[int, int, int, int]:
        if row.pr is None:
            return MUTED
        if row.mergeable is True:
            return STATUS_OK
        if row.mergeable is False:
            return STATUS_FAIL
        return STATUS_PENDING

    def _lamp_tip(self, row: BranchRow) -> str:
        if row.pr is None:
            return "no pull request"
        if row.mergeable is True:
            return f"#{row.pr} mergeable"
        if row.mergeable is False:
            return f"#{row.pr} conflicts"
        return f"#{row.pr} mergeability unknown"

    def _face(self, row: BranchRow) -> str:
        if row.pr is None:
            return row.branch
        return f"#{row.pr}  {row.branch}"

    def _row_tip(self, row: BranchRow) -> str:
        if row.pr is None:
            return f"{row.branch}\nno pull request"
        return f"{row.branch}\n{self._lamp_tip(row)}"

    def _label_row(self, row: BranchRow) -> None:
        btn = self._tag(f"branch_btn_{row.token}")
        if not dpg.does_item_exist(btn):
            return
        pad = (2 * layout.FRAME_PADDING[0] + 4) * float(self._zoom)
        btn_w = float(dpg.get_item_configuration(btn).get("width") or 0)
        dpg.configure_item(btn, label=self._fit(self._face(row), btn, max(1.0, btn_w - pad)))

    def _on_pressed(self, sender, app_data, user_data: str) -> None:
        _ = sender, app_data
        self.send_tickets(user_data)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> BranchSelector:
    node = BranchSelector(parameters)
    node.build_ui(parent, tag_prefix=tag_prefix, width=width, height=height)
    return node


def _hosted(tag_prefix: str) -> Optional[BranchSelector]:
    return _LIVE.get(tag_prefix)


def set_pr_box(tag_prefix: str, value: object) -> bool:
    """SET_PR_BOX. Check or clear the PR filter."""
    node = _hosted(tag_prefix)
    return False if node is None else node.set_pr_box(value)


def set_green_box(tag_prefix: str, value: object) -> bool:
    """SET_GREEN_BOX. False while PR is off."""
    node = _hosted(tag_prefix)
    return False if node is None else node.set_green_box(value)


def set_red_box(tag_prefix: str, value: object) -> bool:
    """SET_RED_BOX. False while PR is off."""
    node = _hosted(tag_prefix)
    return False if node is None else node.set_red_box(value)


def list_tickets(tag_prefix: str) -> list[dict[str, object]]:
    """LIST_TICKETS. Branches on the board. ``id`` is the branch name."""
    node = _hosted(tag_prefix)
    return [] if node is None else node.list_tickets()


def send_tickets(tag_prefix: str, ticket_id: object) -> bool:
    """SEND_TICKETS. Broadcast ``ticket_id``, then fire WHEN."""
    node = _hosted(tag_prefix)
    return False if node is None else node.send_tickets(ticket_id)


def poll_remote(tag_prefix: str) -> None:
    """POLL_REMOTE. Fetch branches and open pulls once."""
    node = _hosted(tag_prefix)
    if node is not None:
        node.poll_remote()


def read_parameters(tag_prefix: str) -> dict[str, str]:
    """Current box and depth values of the instance hosted under ``tag_prefix``.

    The boxes are buttons, so the check lives on the instance (the theme shows
    the same bit). The depth field is the widget. The repo URL is not a
    parameter; it arrives on the REPO input.
    """
    node = _LIVE.get(tag_prefix)
    depth = f"{tag_prefix}::max_depth"
    if node is None or not dpg.does_item_exist(depth):
        return {}
    return {
        PARAM_PR: "1" if node._pr else "0",
        PARAM_GREEN: "1" if node._green else "0",
        PARAM_RED: "1" if node._red else "0",
        PARAM_MAX_DEPTH: str(clamp_depth(dpg.get_value(depth))),
    }


_PREVIEW_ROWS = {
    "one": [BranchRow("feature/widget", 41, True)],
    "many": [
        BranchRow("feature/widget", 41, True),
        BranchRow("feature/conflict", 50, False),
        BranchRow("feature/scoring", 88, None),
    ],
    "long": [
        BranchRow(
            "cursor/rework-the-supervisor-so-every-node-restarts-after-a-reload",
            131,
            True,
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
        pulls = {
            row.branch: (int(row.pr), row.mergeable)
            for row in rows
            if row.pr is not None
        }
        with node._state_lock:
            node._branches = [row.branch for row in rows]
            node._pulls = pulls
        node._ui_queue.put(("ready", None))

    depth = max(DEFAULT_DEPTH, len(rows))
    return {
        "parameters": {PARAM_PR: "1", PARAM_MAX_DEPTH: str(depth)},
        "feed": feed,
    }


def main() -> None:
    raise SystemExit(
        "Branch Selector is graph-hosted. Drop it from the SamDesk catalog."
    )


if __name__ == "__main__":
    main()
