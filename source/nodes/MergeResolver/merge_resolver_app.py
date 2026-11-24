"""Merge Resolver — the board of pull requests that stopped merging.

Every open PR GitHub marks ``mergeable: false`` gets a row. Pressing a
conflicting row orders a factory to fix that PR *on its own branch*, which is
the whole reason the order carries a ``ref``: starting from ``dev`` would
produce a fix that never reaches the branch it is meant to unblock. The
pressed row stays on the board as *fixing* — pulsing, disabled — while the
factory registry in Redis holds a live order for that pull
(``samdesk_contracts.wire.claims``), so a later poll, a restart, or a re-cable
cannot dispatch it twice. A fix whose agent failed re-arms the row with the
reason in its tooltip. A finished fix frees the row; if GitHub still marks the
pull conflicting, it needs another agent. A null ``mergeable`` is GitHub still
calculating, not a resolved conflict, so a fixing row stays until the score
lands.

The pulls are the ones that target the cabled TARGET branch. With no branch
on that cable the board lists every base. It does not assume ``dev``.
"""

from __future__ import annotations

import math
import re
import time
import queue
from dataclasses import dataclass
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
import redis
from samdesk_contracts import clear_fe_error, log_fe_error
from samdesk_ui import layout
from samdesk_ui.board import PollBoard, clamp_depth, plural, row_id, row_theme
from samdesk_ui.cables import (
    dispatch_to_connected_inputs,
    add_repo_pin,
    add_target_pin,
    add_work_order_pin,
    add_when_pin,
    connected_target,
)
from samdesk_contracts.chrome import (
    CONNECTION_LAMP_TIP,
    MUTED,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
    connecting_lamp,
)
from samdesk_contracts.human_gate import (
    MERGE_CHECK_FAILURE,
    check_repo,
    list_merge_prs,
    normalize_repo_url,
    parse_github_repo,
)
from samdesk_contracts.wire.work import (
    FIXES_PR_FIELD,
    WorkUndelivered,
    WorkUnrouted,
)
from samdesk_contracts.wire.claims import CLAIMED, FAILED, SessionOrders, issue_claims

# Graph parameters this node recognizes; declared in parameters.yaml.
PARAM_MAX_DEPTH = "MAX_DEPTH"

ROW_H = layout.ROW_H
DEFAULT_DEPTH = 2
MAX_DEPTH_LIMIT = 20
DEPTH_W = layout.fit_width(layout.W_XS)
DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = 4 * ROW_H + layout.well_height(DEFAULT_DEPTH) + 5 * layout.ITEM_SPACING[1]

COLOR_LIVE = STATUS_OK
COLOR_CONFLICT = STATUS_FAIL
COLOR_FIXING = STATUS_PENDING
COLOR_DIM = MUTED

_ISSUE_HASH = re.compile(r"^#(\d+)$")
_ISSUE_URL = re.compile(
    r"^https?://[^/\s]+/.+/issues/(\d+)(?:[/?#].*)?$",
    re.IGNORECASE,
)
# A queued poll that did not record which base it used (fixtures, previews).
_BASE_UNSET = object()


def _branch_base(raw: str | None) -> tuple[str, str]:
    """Return ``(branch, note)`` for a TARGET cable.

    ``branch`` is the ``base`` passed to ``list_merge_prs``. Empty lists every
    base: this board does not assume ``dev``, and it does not substitute the
    repository's default branch. An issue reference (``#N`` or an issue URL)
    is not a branch. ``note`` says so, and the list stays every base.
    """
    text = str(raw or "").strip()
    if not text:
        return "", ""
    if _ISSUE_HASH.match(text) or _ISSUE_URL.match(text):
        return "", f"{text} is an issue, not a branch"
    return text, ""


FIX_INSTRUCTIONS = """Pull request #{pr} on branch `{branch}` no longer merges into `{base}`.
{url}

Work on `{branch}`: bring `{base}` into it and resolve every conflict so the \
pull request is mergeable again. Keep the branch's own changes intact and \
change nothing the conflict does not require. Run the tests the conflicting \
files touch before you push.

{detail}"""


# Keep live instances alive while their embed windows exist.
_LIVE: dict[str, "MergeResolver"] = {}


@dataclass
class GateRow:
    id: int
    name: str
    url: str
    branch: str
    base: str


class MergeResolver(PollBoard):
    NODE = "MergeResolver"
    WELL = "issue_scroll"
    ROW_GROUP = "issue_row_{}"
    ROW_BUTTON = "issue_btn_{}"
    live = _LIVE

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        # PRs with a live fix order ("fixing"). Rebuilt from Redis claims on
        # every poll; a press adds to it until the next poll sees the order.
        self._stale: set[int] = set()
        # PRs whose newest fix failed: number -> reason ("run failed").
        self._failed: dict[int, str] = {}
        # Orders this process sent (bridge until a factory records them), and
        # when each PR was pressed, so a poll that started earlier cannot
        # re-arm a row pressed while it ran.
        self._sessions = SessionOrders()
        self._pressed: dict[int, float] = {}
        self._clock = 0.0
        # Branch ``list_merge_prs`` filters on. Empty lists every base.
        self._list_base = ""
        self._target_note = ""
        self._target_synced = False
        self._fetch_base = ""
        self._status_detail = ""
        # Connection lamp: off, connecting, connected, error. Not the row lamps.
        # ``_face`` is set once Dear PyGui exists; a headless call must not touch it.
        self._conn_phase = "off"
        self._face = False

    def _report_poll_failure(self, message: str, exc: BaseException, url: str) -> None:
        base = self._fetch_base
        self._ui_queue.put(("conn", False, url, base))
        self._ui_queue.put(("status", message, COLOR_CONFLICT, str(exc), url, base))


    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        """Fill the hosted node with the merge board."""
        self._root_tag = tag_prefix
        self._face = True
        _ = width, height

        # WHEN shares the title. TARGET carries the base name, under the
        # caption, so the pin has its own row. REPO carries the lamp.
        # WORK_ORDER carries the depth field.
        when_pin = add_when_pin(
            tag_prefix,
            role="in",
            node="MergeResolver",
            on_pulse=self.poll_remote,
            caption="",
        )
        target_pin = add_target_pin(
            tag_prefix, role="in", node="MergeResolver", caption=""
        )
        repo_pin = add_repo_pin(tag_prefix, role="in", node="MergeResolver", caption="")
        work_order_pin = add_work_order_pin(
            tag_prefix, role="out", node="MergeResolver", caption=""
        )
        for pin in (when_pin, target_pin, repo_pin, work_order_pin):
            for spacer in dpg.get_item_children(pin, 1) or ():
                dpg.configure_item(spacer, show=False)
        self._seat_poll_pin(when_pin)
        layout.tooltip(when_pin, "poll the remote")
        layout.tooltip(target_pin, "base branch this board reads")
        layout.tooltip(work_order_pin, "work order")

        with self._layout:
            base_host = dpg.add_group(parent=target_pin)
            dpg.bind_item_theme(base_host, layout.node_body_theme())
            with layout.row(base_host, self._tag("base_row")):
                layout.status_line(
                    self._tag("base_row"),
                    self._tag("base_text"),
                    "every base",
                )
            head = dpg.add_group(parent=repo_pin)
            dpg.bind_item_theme(head, layout.node_body_theme())
            with layout.row(head, self._tag("status_row")):
                layout.lamp(
                    self._tag("status_row"),
                    self._tag("conn_light_dl"),
                    self._tag("conn_light"),
                    STATUS_FAIL,
                )
                layout.status_line(self._tag("status_row"), self._tag("status_text"), "Idle")
                self._apply_status_tips()
            controls = dpg.add_group(parent=work_order_pin)
            dpg.bind_item_theme(controls, layout.node_body_theme())
            layout.list_row(
                controls,
                self._tag("controls_row"),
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
                            "tooltip": "rows the board shows before it scrolls",
                        },
                    ),
                ],
            )
            body = dpg.add_node_attribute(parent=parent, attribute_type=dpg.mvNode_Attr_Static)
            dpg.bind_item_theme(body, layout.node_body_theme())
            # Reserved at MAX_DEPTH in _apply_layout so the node does not
            # resize as conflicts arrive. Extra rows scroll.
            layout.list_well(
                body, self._tag("issue_scroll"), self._max_depth, scope=layout.LayoutScope()
            )
            dpg.configure_item(self._tag("issue_scroll"), no_scrollbar=True)

        dpg.set_item_user_data(parent, self._attach())
        self._paint_connection()
        self._start_services()
        _LIVE[tag_prefix] = self

    def _evaluate(self, dt: float) -> None:
        if not dpg.does_item_exist(self._root_tag):
            return
        self._clock += dt
        self._sync_url_from_connection()
        self._sync_target_from_connection()
        self._drain_ui_queue()
        self._pulse_fixing()
        if self._conn_phase == "connecting":
            self._paint_connection()

    def poll_remote(self) -> None:
        """POLL_REMOTE. Copy TARGET on this thread, then fetch once."""
        self._sync_target_from_connection()
        super().poll_remote()
        url = (self._current_repo_url or "").strip()
        self._conn_phase = "connecting" if url else "off"
        self._paint_connection()

    def _sync_target_from_connection(self) -> None:
        """Follow the TARGET cable. A new branch clears rows; the next WHEN polls."""
        list_base, note = _branch_base(connected_target(self._root_tag))
        with self._state_lock:
            first = not self._target_synced
            previous = self._list_base
            self._list_base = list_base
            self._target_note = note
            self._target_synced = True
        self._apply_status_tips()
        if first or previous == list_base:
            return
        self._clear_board()

    def _base_phrase(self) -> str:
        """The base the lamp and the status tooltip name."""
        base = f"base {self._list_base}" if self._list_base else "every base"
        if self._target_note:
            return f"{self._target_note} · {base}"
        return base

    def _lamp_tip(self) -> str:
        return f"{CONNECTION_LAMP_TIP} · {self._base_phrase()}"

    def _paint_connection(self) -> None:
        """Connection lamp only. Row lamps stay on their own colors."""
        if not self._face:
            return
        phase = self._conn_phase
        if phase == "connecting":
            canonical = STATUS_PENDING
            shown = connecting_lamp(time.monotonic())
        elif phase == "connected":
            canonical = shown = COLOR_LIVE
        elif phase == "error":
            canonical = shown = COLOR_CONFLICT
        else:
            # No cable, or a read that has not landed. Red, so the lamp stays visible.
            canonical = shown = STATUS_FAIL
        tag = self._tag("conn_light")
        if not dpg.does_item_exist(tag):
            return
        dpg.configure_item(tag, fill=shown, color=shown)
        dpg.set_item_user_data(tag, canonical)

    def _show_base(self) -> None:
        """The TARGET row names the base. A long branch is shortened; the tip is whole."""
        tag = self._tag("base_text")
        if not dpg.does_item_exist(tag):
            return
        face = self._list_base or "every base"
        dpg.set_value(tag, self._fit(face, tag, float(layout.W_M)))
        self._set_tip(tag, self._base_phrase())

    def _apply_status_tips(self) -> None:
        detail = self._status_detail or "conflicting PRs · agents fixing"
        phrase = self._base_phrase()
        if phrase not in detail:
            detail = f"{detail} · {phrase}"
        self._set_tip(self._tag("status_text"), detail)
        self._set_lamp_tip(self._lamp_tip())
        self._show_base()

    def _set_lamp_tip(self, text: str) -> None:
        hover = f"{self._tag('conn_light_dl')}::hover"
        text_tag = f"{hover}::tip_text"
        if dpg.does_item_exist(text_tag):
            dpg.set_value(text_tag, text)
            return
        if not dpg.does_item_exist(hover):
            return
        tip = f"{hover}::tip"
        if dpg.does_item_exist(tip):
            dpg.delete_item(tip)
        with dpg.tooltip(parent=hover, tag=tip):
            dpg.add_text(text, wrap=layout.W_XL, tag=text_tag)

    def _merge_base(self, row: GateRow) -> str:
        """Branch the pull merges into. A cabled TARGET fills an empty one."""
        return row.base or self._list_base

    # --- input ---

    def _clear_board(self) -> None:
        for rid in list(self._rows):
            self._drop_row(rid)
        self._stale.clear()
        self._failed.clear()
        self._apply_layout()
        if not self._current_repo_url or self._conn_phase == "connecting":
            # A base change drops the in-flight read. No cable is not a color.
            self._conn_phase = "off"
            self._paint_connection()
        if self._current_repo_url:
            self._set_status("Connected", COLOR_DIM, "reading the repo")
            return
        self._set_status("No Git connection", COLOR_DIM, "")

    def _sync_rows(
        self,
        rows: list[GateRow],
        unscored: Optional[list[int]] = None,
        claims: Optional[dict[int, tuple[str, str]]] = None,
        started: float = 0.0,
    ) -> None:
        conflict_ids = {row.id for row in rows}
        pending = set(unscored or ())
        if claims is not None:
            # Redis is the record. Keep only presses newer than this read.
            pressed = {rid for rid, at in self._pressed.items() if at >= started}
            self._pressed = {rid: at for rid, at in self._pressed.items() if rid in pressed}
            self._stale = {n for n, (state, _r) in claims.items() if state == CLAIMED} | pressed
            self._failed = {
                n: reason
                for n, (state, reason) in claims.items()
                if state == FAILED and n not in self._stale
            }
        # A null mergeable is GitHub rescoring, not a resolved conflict.
        self._stale &= conflict_ids | pending
        # Confirmed conflicts stay. A dispatched row also stays while that
        # score is still pending. An unscored pull nobody sent leaves.
        shown = conflict_ids | (self._stale & pending)
        for rid in list(self._rows):
            if rid not in shown:
                self._drop_row(rid)
        for row in rows:
            self._ensure_row(row)
        self._apply_layout()
        self._show_summary()

    def list_tickets(self) -> list[dict[str, str]]:
        """Conflicting pulls on the board. ``id`` is what SEND_TICKET takes."""
        return [
            {
                "id": str(row.id),
                "title": row.name,
                "url": row.url,
                "branch": row.branch,
                "base": row.base,
                "fixing": "1" if row.id in self._stale else "",
            }
            for row in self._rows.values()
        ]

    def send_ticket(self, ticket_id: object) -> bool:
        """Send one id from LIST_TICKETS. Same path as the row button."""
        issue_id = row_id(ticket_id)
        if issue_id is None or issue_id not in self._rows or issue_id in self._stale:
            return False
        self._on_row_pressed(None, None, issue_id)
        return issue_id in self._stale

    # --- polling ---

    def _fetch_once(self) -> None:
        with self._state_lock:
            url = self._current_repo_url
            list_base = self._list_base
        self._fetch_base = list_base

        if not url:
            self._ui_queue.put(("conn", None, "", list_base))
            self._ui_queue.put(("status", "No Git connection", COLOR_DIM, "", "", list_base))
            return

        parsed = parse_github_repo(url)
        if not parsed:
            log_fe_error(
                "MergeResolver", "Unsupported repo URL", instance=self._root_tag
            )
            self._ui_queue.put(("conn", False, url, list_base))
            self._ui_queue.put(
                (
                    "status",
                    "Unsupported repo URL",
                    COLOR_CONFLICT,
                    "GitHub https or SSH URL required",
                    url,
                    list_base,
                )
            )
            return

        owner, repo = parsed
        started = time.monotonic()
        ok, rows, err, unscored = self._fetch_rows(owner, repo, list_base)
        if not ok:
            log_fe_error(
                "MergeResolver",
                err or "GitHub unreachable",
                instance=self._root_tag,
            )
            self._ui_queue.put(("conn", False, url, list_base))
            self._ui_queue.put(
                (
                    "status",
                    "GitHub unreachable",
                    COLOR_CONFLICT,
                    err or "Connection failed",
                    url,
                    list_base,
                )
            )
            return
        clear_fe_error("MergeResolver", instance=self._root_tag)
        claims = self._read_claims(owner, repo)
        self._ui_queue.put(("conn", True, url, list_base))
        self._ui_queue.put(("sync", rows, unscored, url, claims, started, list_base))

    def _read_claims(self, owner: str, repo: str) -> Optional[dict[int, tuple[str, str]]]:
        """Worker thread: live and failed fix orders for this repo, or ``None``
        when Redis cannot be read (the board then keeps its own marks)."""
        if self._redis is None:
            self._connect_redis()
        if self._redis is None:
            return None
        try:
            return issue_claims(
                self._redis, owner, repo, self._sessions.live(), handoff_holds=False
            )
        except (redis.RedisError, OSError) as exc:
            log_fe_error(
                "MergeResolver", f"Redis read failed: {exc}", exc, instance=self._root_tag
            )
            self._redis = None
            return None

    def _fetch_rows(
        self, owner: str, repo: str, list_base: str = ""
    ) -> tuple[bool, list[GateRow], Optional[str], list[int]]:
        ok, err = check_repo(owner, repo)
        if not ok:
            return False, [], err, []

        # Empty lists every base. A cabled branch is the only filter. Never dev.
        unscored: list[int] = []
        ok, prs, err = list_merge_prs(
            owner,
            repo,
            MERGE_CHECK_FAILURE,
            unscored=unscored,
            base=list_base or None,
        )
        if not ok:
            return False, [], err, []

        rows = [
            GateRow(
                id=pr.number,
                name=pr.title,
                url=pr.url,
                branch=pr.branch,
                base=pr.base or list_base,
            )
            for pr in prs
        ]
        return True, rows, None, unscored

    # --- rendering ---

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                msg = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            kind = msg[0]
            if kind == "conn":
                fetched_for = msg[2] if len(msg) > 2 else None
                fetched_base = msg[3] if len(msg) > 3 else _BASE_UNSET
                if not self._accepts_result(fetched_for, fetched_base):
                    continue
                if msg[1] is None:
                    self._conn_phase = "off"
                elif msg[1]:
                    self._conn_phase = "connected"
                else:
                    self._conn_phase = "error"
                self._paint_connection()
            elif kind == "status":
                fetched_for = msg[4] if len(msg) > 4 else None
                fetched_base = msg[5] if len(msg) > 5 else _BASE_UNSET
                if not self._accepts_result(fetched_for, fetched_base):
                    continue
                detail = msg[3] if len(msg) > 3 else ""
                self._set_status(msg[1], msg[2], detail)
            elif kind == "sync":
                pending = msg[2] if len(msg) > 2 else None
                fetched_for = msg[3] if len(msg) > 3 else None
                claims = msg[4] if len(msg) > 4 else None
                started = msg[5] if len(msg) > 5 else 0.0
                fetched_base = msg[6] if len(msg) > 6 else _BASE_UNSET
                if not self._accepts_result(fetched_for, fetched_base):
                    continue
                self._sync_rows(msg[1], pending, claims, started)

    def _set_status(
        self, text: str, color: tuple[int, int, int, int], detail: str = ""
    ) -> None:
        tag = self._tag("status_text")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, text)
            dpg.configure_item(tag, color=color)
        self._status_detail = detail
        self._apply_status_tips()

    def _accepts_result(self, fetched_for: object, fetched_base: object) -> bool:
        """Drop a poll for a repo or base this board is no longer reading."""
        if not self._accepts_repo(fetched_for):
            return False
        if fetched_base is _BASE_UNSET:
            return True
        return fetched_base == self._list_base

    def _show_summary(self) -> None:
        total = len(self._rows)
        fixing = len(self._stale & set(self._rows))
        blocked = sum(1 for row in self._rows.values() if not row.branch)
        if not total:
            if self._list_base:
                detail = f"every open PR into {self._list_base} merges"
            else:
                detail = "every open PR merges"
            self._set_status("Connected · all clear", COLOR_LIVE, detail)
            return
        parts = ["Connected", plural(total, "conflict")]
        if fixing:
            parts.append(f"{fixing} fixing")
        waiting = total - fixing - blocked
        # Blue means an agent is working. A board of only branchless PRs is
        # stuck, so those rows stay red.
        color = COLOR_FIXING if fixing and waiting == 0 else COLOR_CONFLICT
        detail = (
            f"{plural(waiting, 'PR')} waiting for an agent · "
            f"{fixing} being fixed · {blocked} without a head branch"
        )
        self._set_status(" · ".join(parts), color, detail)

    def _row_state(self, row: GateRow) -> str:
        if not row.branch:
            return "blocked"
        if row.id in self._stale:
            return "fixing"
        return "conflict"

    def _row_label(self, row: GateRow) -> str:
        """The branch is what the operator is deciding about, so lead with it."""
        if row.branch:
            return f"#{row.id} {row.branch}"
        return f"#{row.id} {row.name}"

    def _row_tip(self, row: GateRow) -> str:
        state = self._row_state(row)
        failed = self._failed.get(row.id, "")
        lead = {
            "conflict": (
                f"last fix: {failed} · press to send another agent"
                if failed
                else "conflicting · press to send an agent"
            ),
            "fixing": "an agent is fixing this · leaves when GitHub can merge it",
            "blocked": "no head branch · an agent has nowhere to stand",
        }[state]
        lines = [f"#{row.id} {row.name}".strip()]
        shown = self._merge_base(row)
        if row.branch and shown:
            lines.append(f"{row.branch} → {shown}")
        elif row.branch:
            lines.append(row.branch)
        lines.append(lead)
        return "\n".join(lines)

    def _label_row(self, row: GateRow) -> None:
        btn = self._tag(f"issue_btn_{row.id}")
        if not dpg.does_item_exist(btn):
            return
        pad = (2 * layout.FRAME_PADDING[0] + 4) * float(self._zoom)
        btn_w = float(dpg.get_item_configuration(btn).get("width") or 0)
        label = self._fit(self._row_label(row), btn, max(1.0, btn_w - pad))
        dpg.configure_item(btn, label=label)

    def _ensure_row(self, row: GateRow) -> None:
        if row.id not in self._rows:
            scroll = self._tag("issue_scroll")
            if not dpg.does_item_exist(scroll):
                return
            scope = layout.LayoutScope()
            layout.list_row(
                scroll,
                self._tag(f"issue_row_{row.id}"),
                [
                    (
                        "lamp",
                        layout.LAMP,
                        self._tag(f"issue_light_dl_{row.id}"),
                        {
                            "dot": self._tag(f"issue_light_{row.id}"),
                            "color": COLOR_DIM,
                            "tooltip": "red: conflicting · blue: agent fixing · grey: no branch",
                        },
                    ),
                    (
                        "button",
                        layout.FLEX,
                        self._tag(f"issue_btn_{row.id}"),
                        {
                            "label": "",
                            "callback": self._on_row_pressed,
                            "user_data": row.id,
                        },
                    ),
                ],
                scope=scope,
            )
            self._add_tip(self._tag(f"issue_btn_{row.id}"), "")
            dpg.bind_item_theme(self._tag(f"issue_btn_{row.id}"), row_theme("MergeResolver"))
            self._row_layouts[row.id] = scope
            if self._zoom != 1.0:
                scope.apply_zoom(self._zoom)

        self._rows[row.id] = row
        if self._zoom != 1.0:
            self._fit_row_widths()
        btn = self._tag(f"issue_btn_{row.id}")
        if dpg.does_item_exist(btn):
            dpg.configure_item(btn, enabled=self._row_state(row) == "conflict")
        self._label_row(row)
        self._set_tip(btn, self._row_tip(row))
        self._set_row_light(row)

    def _set_row_light(self, row: GateRow) -> None:
        tag = self._tag(f"issue_light_{row.id}")
        if not dpg.does_item_exist(tag):
            return
        color = {
            "conflict": COLOR_CONFLICT,
            "fixing": COLOR_FIXING,
            "blocked": COLOR_DIM,
        }[self._row_state(row)]
        dpg.configure_item(tag, fill=color, color=color)

    def _pulse_fixing(self) -> None:
        if not self._stale:
            return
        glow = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(self._clock * 4.0))
        r, g, b, _a = COLOR_FIXING
        color = (r, g, b, int(255 * glow))
        for rid in self._stale:
            tag = self._tag(f"issue_light_{rid}")
            if dpg.does_item_exist(tag):
                dpg.configure_item(tag, fill=color, color=color)

    # --- dispatch ---

    def _mark_sent(self, issue_id: int, order_ids) -> None:
        self._sessions.remember(order_ids)
        self._pressed[issue_id] = time.monotonic()
        self._failed.pop(issue_id, None)
        self._stale.add(issue_id)

    def _on_row_pressed(self, sender, app_data, user_data: int) -> None:
        issue_id = user_data
        if issue_id in self._stale:
            return
        row = self._rows.get(issue_id)
        if row is None:
            return

        branch = row.branch
        if not branch:
            log_fe_error(
                "MergeResolver",
                f"No PR branch on #{issue_id}",
                instance=self._root_tag,
            )
            self._set_status(f"No PR branch on #{issue_id}", COLOR_CONFLICT)
            return
        base = self._merge_base(row) or "the base it targets"

        with self._state_lock:
            url = self._current_repo_url
        parsed = parse_github_repo(url)
        if not parsed:
            log_fe_error(
                "MergeResolver", "Unsupported repo URL", instance=self._root_tag
            )
            self._set_status("Unsupported repo URL", COLOR_CONFLICT, "GitHub https or SSH URL required")
            return
        owner, repo = parsed
        repo_url = normalize_repo_url(url, owner, repo)

        ticket_name = f"merge-fix-pr-{row.id}"
        instructions = FIX_INSTRUCTIONS.format(
            pr=row.id,
            branch=branch,
            base=base,
            url=row.url,
            detail=(row.name or "").strip(),
        )

        contract = {
            "repo_url": repo_url,
            "ref": branch,
            "title": ticket_name,
            "instructions": instructions,
            "auto_pr": True,
            "issue": str(issue_id),
            # The order is a fix on this pull. A head named ``dev`` or ``main``
            # must not read as a new-pull order downstream.
            FIXES_PR_FIELD: str(issue_id),
        }

        if self._redis is None:
            self._connect_redis()
        if self._redis is None:
            log_fe_error(
                "MergeResolver", "Redis unavailable", instance=self._root_tag
            )
            self._set_status("Redis unavailable", COLOR_CONFLICT, "could not dispatch")
            return

        try:
            order_ids = dispatch_to_connected_inputs(
                self._redis, self._root_tag, contract, pin="work_order"
            )
        except WorkUndelivered as exc:
            log_fe_error(
                "MergeResolver",
                f"Not delivered #{issue_id}: {exc}",
                exc,
                instance=self._root_tag,
            )
            self._set_status(
                f"Not delivered #{issue_id}",
                COLOR_CONFLICT,
                str(exc),
            )
            if exc.delivered:
                # Part of the dispatch landed: that fix is in hand.
                self._mark_sent(issue_id, exc.delivered)
                self._ensure_row(row)
            return
        except WorkUnrouted:
            log_fe_error(
                "MergeResolver", "no WORK_ORDER input", instance=self._root_tag
            )
            self._set_status(
                "no WORK_ORDER input",
                COLOR_CONFLICT,
                "cable work_order into Task Stage",
            )
            return
        except ValueError as exc:
            log_fe_error(
                "MergeResolver",
                f"Cannot dispatch #{issue_id}: {exc}",
                exc,
                instance=self._root_tag,
            )
            self._set_status(f"Cannot dispatch #{issue_id}", COLOR_CONFLICT, str(exc))
            return
        except redis.RedisError as exc:
            log_fe_error(
                "MergeResolver",
                f"Redis publish failed: {exc}",
                exc,
                instance=self._root_tag,
            )
            self._set_status("Redis publish failed", COLOR_CONFLICT, str(exc))
            self._redis = None
            return

        self._mark_sent(issue_id, order_ids)
        self._ensure_row(row)
        self._show_summary()
        self._set_tip(
            self._tag("status_text"),
            f"#{issue_id} sent to {plural(len(order_ids), 'WORK input')} on {branch}",
        )


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    """Module-level builder for FeSpec / SamDesk graph hosting."""
    MergeResolver(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def poll_remote(tag_prefix: str) -> None:
    """POLL_REMOTE. Fetch conflicting pulls on the hosted node ``tag_prefix``."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return
    node.poll_remote()


def list_tickets(tag_prefix: str) -> list[dict[str, str]]:
    """LIST_TICKETS. Conflicting pulls on the hosted board. Empty when nothing is hosted."""
    node = _LIVE.get(tag_prefix)
    return [] if node is None else node.list_tickets()


def send_ticket(tag_prefix: str, ticket_id: object) -> bool:
    """SEND_TICKET. Dispatch ``ticket_id`` from LIST_TICKETS."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.send_ticket(ticket_id)


def read_parameters(tag_prefix: str) -> dict[str, str]:
    """Current parameter values of the instance hosted under ``tag_prefix``.

    The repo URL is not a parameter; it arrives on the REPO input.
    """
    depth_tag = f"{tag_prefix}::max_depth"
    if not dpg.does_item_exist(depth_tag):
        return {}
    return {PARAM_MAX_DEPTH: str(clamp_depth(dpg.get_value(depth_tag)))}


_PREVIEW_ROWS = {
    "one": [GateRow(12, "Add widget tests", "", "cursor/add-widget-tests-ed2e", "dev")],
    "many": [
        GateRow(12, "Add widget tests", "", "cursor/add-widget-tests-ed2e", "dev"),
        GateRow(14, "Stream logs", "", "cursor/stream-logs-9a01", "dev"),
        GateRow(17, "Orphaned fork", "", "", "dev"),
    ],
    "long": [
        GateRow(
            131,
            "Rework the supervisor so every node restarts after a canvas reload",
            "",
            "cursor/rework-supervisor-restart-after-canvas-reload-and-graph-swap-6edf",
            "dev",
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
        if state == "many":
            node._stale.add(14)
        node._ui_queue.put(("conn", True))
        node._ui_queue.put(("sync", list(rows)))

    depth = max(DEFAULT_DEPTH, len(rows))
    return {"parameters": {PARAM_MAX_DEPTH: str(depth)}, "feed": feed}


def main() -> None:
    raise SystemExit(
        "Auto Integrate FE is graph-hosted. Drop it from the SamDesk Catalog."
    )


if __name__ == "__main__":
    main()
