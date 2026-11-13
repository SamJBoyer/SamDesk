"""Merge Resolver — the board of pull requests that stopped merging.

Every open PR GitHub marks ``mergeable: false`` gets a row. Pressing a
conflicting row orders a factory to fix that PR *on its own branch*, which is
the whole reason the order carries a ``ref``: starting from ``dev`` would
produce a fix that never reaches the branch it is meant to unblock. The
pressed row stays on the board as *fixing* — pulsing, disabled — until GitHub
stops listing the PR, so a later poll cannot dispatch it twice and the
operator can see which conflicts are already in hand. A null ``mergeable``
is GitHub still calculating, not a resolved conflict, so that row stays
fixing until the score lands.
"""

from __future__ import annotations

import math
import queue
import threading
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
from samdesk_ui.cables import (
    dispatch_to_connected_sinks,
    add_gh_pin,
    add_whatwhy_pin,
    add_when_pin,
    connected_gh_url,
    current_graph,
)
from samdesk_contracts.chrome import FRAME, MUTED, STATUS_FAIL, STATUS_OK, STATUS_PENDING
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
from samdesk_contracts.wire.factory import DEFAULT_STARTING_REF
from samdesk_ui.zoom import scaled_size, snap_style

# Graph parameters this node recognizes; declared in parameters.yaml.
PARAM_MAX_DEPTH = "MAX_DEPTH"

ROW_H = layout.ROW_H
DEFAULT_DEPTH = 2
MAX_DEPTH_LIMIT = 20
DEPTH_W = layout.fit_width(layout.W_XS)
DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = 3 * ROW_H + layout.well_height(DEFAULT_DEPTH) + 4 * layout.ITEM_SPACING[1]

COLOR_LIVE = STATUS_OK
COLOR_CONFLICT = STATUS_FAIL
COLOR_FIXING = STATUS_PENDING
COLOR_DIM = MUTED

ELLIPSIS = "…"

FIX_INSTRUCTIONS = """Pull request #{pr} on branch `{branch}` no longer merges into `{base}`.
{url}

Work on `{branch}`: bring `{base}` into it and resolve every conflict so the \
pull request is mergeable again. Keep the branch's own changes intact and \
change nothing the conflict does not require. Run the tests the conflicting \
files touch before you push.

{detail}"""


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


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


_ROW_THEME = "MergeResolver::row_theme"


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


# Keep live instances alive while their embed windows exist.
_LIVE: dict[str, "MergeResolver"] = {}


@dataclass
class GateRow:
    id: int
    name: str
    url: str
    branch: str
    base: str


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


class MergeResolver:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        self._ui_queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._poll_thread: Optional[threading.Thread] = None
        self._state_lock = threading.Lock()
        values = coerce_parameters(parameters)
        # Repo URL comes only from the GH sink, copied in on each frame.
        self._current_repo_url = ""
        self._max_depth = _clamp_depth(values.get(PARAM_MAX_DEPTH, "") or DEFAULT_DEPTH)
        self._rows: dict[int, GateRow] = {}
        # Dispatched PRs. They stay on the board as "fixing" until GitHub
        # drops them. A null mergeable does not drop them.
        self._stale: set[int] = set()
        self._redis: Optional[redis.Redis] = None
        self.redis_url = resolve_redis_url()
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._row_layouts: dict[int, layout.LayoutScope] = {}
        self._zoom = 1.0
        self._clock = 0.0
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
        """Fill the hosted node with the merge board."""
        self._root_tag = tag_prefix
        _ = width, height

        # The GH sink sits on the row whose lamp reports that cable, and the
        # WHATWHY source on the row that picks what gets dispatched. The poll
        # jack shares the title row so it does not open a blank band.
        when_pin = add_when_pin(
            tag_prefix,
            role="in",
            node="MergeResolver",
            on_pulse=self.poll_remote,
            caption="",
        )
        gh_pin = add_gh_pin(tag_prefix, role="in", node="MergeResolver", caption="")
        whatwhy_pin = add_whatwhy_pin(
            tag_prefix, role="out", node="MergeResolver", caption=""
        )
        for pin in (when_pin, gh_pin, whatwhy_pin):
            for spacer in dpg.get_item_children(pin, 1) or ():
                dpg.configure_item(spacer, show=False)
        self._seat_poll_pin(when_pin)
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
                    COLOR_DIM,
                    tooltip="green: repo read · red: GitHub error · grey: no gh cable",
                )
                layout.status_line(self._tag("status_row"), self._tag("status_text"), "Idle")
                self._add_tip(self._tag("status_text"), "conflicting PRs · agents fixing")
            controls = dpg.add_group(parent=whatwhy_pin)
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
        self._start_services()
        _LIVE[tag_prefix] = self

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
        self._poll_thread = threading.Thread(
            target=self._poll_loop, name="auto-integrate-poll", daemon=True
        )
        self._poll_thread.start()

    def _evaluate(self, dt: float) -> None:
        if not dpg.does_item_exist(self._root_tag):
            return
        self._clock += dt
        self._sync_url_from_connection()
        self._drain_ui_queue()
        self._pulse_fixing()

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

    # --- input ---

    def _set_conn_light(self, color: tuple[int, int, int, int]) -> None:
        tag = self._tag("conn_light")
        if dpg.does_item_exist(tag):
            dpg.configure_item(tag, fill=color, color=color)

    def _sync_url_from_connection(self) -> None:
        url = connected_gh_url(self._root_tag) or ""
        with self._state_lock:
            previous = self._current_repo_url
            self._current_repo_url = url
        if previous == url:
            return
        # First attach only records the URL. Cabling git does not fetch, and
        # the board stays Idle until a poll. Moving or dropping the cable
        # clears rows and fixes that belonged to the previous URL.
        if not previous:
            return
        self._clear_board()

    def _clear_board(self) -> None:
        for rid in list(self._rows):
            self._drop_row(rid)
        self._stale.clear()
        self._apply_layout()
        if self._current_repo_url:
            self._set_status("Connected", COLOR_DIM, "reading the repo")
        else:
            self._set_status("No Git connection", COLOR_DIM, "")

    def _accepts_repo(self, fetched_for: object) -> bool:
        """Poll messages carry the URL they were fetched for. Fixtures omit it."""
        if fetched_for is None:
            return True
        return str(fetched_for) == self._current_repo_url

    def _drop_row(self, rid: int) -> None:
        tag = self._tag(f"issue_row_{rid}")
        if dpg.does_item_exist(tag):
            dpg.delete_item(tag)
        self._rows.pop(rid, None)
        scope = self._row_layouts.pop(rid, None)
        if scope is not None:
            scope.release()

    def _sync_rows(
        self, rows: list[GateRow], unscored: Optional[list[int]] = None
    ) -> None:
        conflict_ids = {row.id for row in rows}
        pending = set(unscored or ())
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
        issue_id = _ticket_id(ticket_id)
        if issue_id is None or issue_id not in self._rows or issue_id in self._stale:
            return False
        self._on_row_pressed(None, None, issue_id)
        return issue_id in self._stale

    def poll_remote(self) -> None:
        """Fetch conflicting pulls from the cabled gh remote.

        A WHEN cable calls this. The gh URL is copied here, on
        the UI thread, and the fetch runs once. Nothing polls on a timer.
        """
        self._sync_url_from_connection()
        self._wake.set()

    # --- polling ---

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
                log_fe_error("MergeResolver", message, exc, instance=self._root_tag)
                self._ui_queue.put(("conn", False, url))
                self._ui_queue.put(("status", message, COLOR_CONFLICT, str(exc), url))

    def _fetch_once(self) -> None:
        with self._state_lock:
            url = self._current_repo_url

        if not url:
            self._ui_queue.put(("conn", None, ""))
            self._ui_queue.put(("status", "No Git connection", COLOR_DIM, "", ""))
            return

        parsed = parse_github_repo(url)
        if not parsed:
            log_fe_error(
                "MergeResolver", "Unsupported repo URL", instance=self._root_tag
            )
            self._ui_queue.put(("conn", False, url))
            self._ui_queue.put(
                (
                    "status",
                    "Unsupported repo URL",
                    COLOR_CONFLICT,
                    "GitHub https or SSH URL required",
                    url,
                )
            )
            return

        owner, repo = parsed
        ok, rows, err, unscored = self._fetch_rows(owner, repo)
        if not ok:
            log_fe_error(
                "MergeResolver",
                err or "GitHub unreachable",
                instance=self._root_tag,
            )
            self._ui_queue.put(("conn", False, url))
            self._ui_queue.put(
                (
                    "status",
                    "GitHub unreachable",
                    COLOR_CONFLICT,
                    err or "Connection failed",
                    url,
                )
            )
            return
        clear_fe_error("MergeResolver", instance=self._root_tag)
        self._ui_queue.put(("conn", True, url))
        self._ui_queue.put(("sync", rows, unscored, url))

    def _fetch_rows(
        self, owner: str, repo: str
    ) -> tuple[bool, list[GateRow], Optional[str], list[int]]:
        ok, err = check_repo(owner, repo)
        if not ok:
            return False, [], err, []

        unscored: list[int] = []
        ok, prs, err = list_merge_prs(
            owner, repo, MERGE_CHECK_FAILURE, unscored=unscored
        )
        if not ok:
            return False, [], err, []

        rows = [
            GateRow(
                id=pr.number,
                name=pr.title,
                url=pr.url,
                branch=pr.branch,
                base=pr.base,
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
                if not self._accepts_repo(fetched_for):
                    continue
                if msg[1] is None:
                    self._set_conn_light(COLOR_DIM)
                else:
                    self._set_conn_light(COLOR_LIVE if msg[1] else COLOR_CONFLICT)
            elif kind == "status":
                fetched_for = msg[4] if len(msg) > 4 else None
                if not self._accepts_repo(fetched_for):
                    continue
                detail = msg[3] if len(msg) > 3 else ""
                self._set_status(msg[1], msg[2], detail)
            elif kind == "sync":
                pending = msg[2] if len(msg) > 2 else None
                fetched_for = msg[3] if len(msg) > 3 else None
                if not self._accepts_repo(fetched_for):
                    continue
                self._sync_rows(msg[1], pending)

    def _set_status(
        self, text: str, color: tuple[int, int, int, int], detail: str = ""
    ) -> None:
        tag = self._tag("status_text")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, text)
            dpg.configure_item(tag, color=color)
        self._set_tip(tag, detail or "conflicting PRs · agents fixing")

    def _show_summary(self) -> None:
        total = len(self._rows)
        fixing = len(self._stale & set(self._rows))
        blocked = sum(1 for row in self._rows.values() if not row.branch)
        if not total:
            self._set_status("Connected · all clear", COLOR_LIVE, "every open PR merges")
            return
        parts = ["Connected", _plural(total, "conflict")]
        if fixing:
            parts.append(f"{fixing} fixing")
        waiting = total - fixing - blocked
        # Blue means an agent is working. A board of only branchless PRs is
        # stuck, so those rows stay red.
        color = COLOR_FIXING if fixing and waiting == 0 else COLOR_CONFLICT
        detail = (
            f"{_plural(waiting, 'PR')} waiting for an agent · "
            f"{fixing} being fixed · {blocked} without a head branch"
        )
        self._set_status(" · ".join(parts), color, detail)

    def _add_tip(self, tag: str, text: str) -> None:
        with dpg.tooltip(parent=tag, tag=f"{tag}::tip"):
            dpg.add_text(text, wrap=layout.W_XL, tag=f"{tag}::tip_text")

    def _set_tip(self, tag: str, text: str) -> None:
        tip_text = f"{tag}::tip_text"
        if dpg.does_item_exist(tip_text):
            dpg.set_value(tip_text, text)

    def _visible_rows(self) -> int:
        """Rows the well reserves. MAX_DEPTH is claimed up front."""
        return self._max_depth

    def _apply_layout(self) -> None:
        scroll = self._tag("issue_scroll")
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
        """Fill the rows MAX_DEPTH reserved that no conflict is using.

        A child window publishes no screen rect, so the unused part of the
        queue would not hold the node open. The filler sits under the rows.
        """
        scroll = self._tag("issue_scroll")
        pad = self._tag("depth_pad")
        if not dpg.does_item_exist(scroll):
            return
        height = _reserved_pad_height(len(self._rows), self._visible_rows(), self._zoom)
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
        """Match each row to the well's inner width after pixel snapping.

        Scaling the lamp and the label independently is a pixel wider than the
        padded well at some wheel steps (0.909), which scrolls the row sideways.
        """
        flex = layout.fitted_flex_width((layout.LAMP,), layout.W_XL, self._zoom)
        for rid in self._rows:
            btn = self._tag(f"issue_btn_{rid}")
            if dpg.does_item_exist(btn):
                dpg.configure_item(btn, width=flex)

    def _apply_zoom(self, zoom: float) -> None:
        self._zoom = float(zoom)
        self._layout.apply_zoom(self._zoom)
        for scope in self._row_layouts.values():
            scope.apply_zoom(self._zoom)
        self._fit_row_widths()
        self._apply_layout()
        for row in self._rows.values():
            self._label_row(row)

    def _on_depth_changed(self, sender, app_data, user_data=None) -> None:
        depth = _clamp_depth(
            app_data if app_data is not None else dpg.get_value(sender)
        )
        self._max_depth = depth
        if dpg.does_item_exist(sender):
            dpg.set_value(sender, depth)
        self._apply_layout()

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
        lead = {
            "conflict": "conflicting · press to send an agent",
            "fixing": "an agent is fixing this · leaves when GitHub can merge it",
            "blocked": "no head branch · an agent has nowhere to stand",
        }[state]
        lines = [f"#{row.id} {row.name}".strip()]
        if row.branch:
            lines.append(f"{row.branch} → {row.base or DEFAULT_STARTING_REF}")
        lines.append(lead)
        return "\n".join(lines)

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
            dpg.bind_item_theme(self._tag(f"issue_btn_{row.id}"), _row_theme())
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
        base = row.base or DEFAULT_STARTING_REF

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
            order_ids = dispatch_to_connected_sinks(
                self._redis, self._root_tag, contract, pin="whatwhy"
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
                self._stale.add(issue_id)
                self._ensure_row(row)
            return
        except WorkUnrouted:
            log_fe_error(
                "MergeResolver", "no WHATWHY sink", instance=self._root_tag
            )
            self._set_status(
                "no WHATWHY sink",
                COLOR_CONFLICT,
                "cable WHATWHY out to a work stage",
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

        self._stale.add(issue_id)
        self._ensure_row(row)
        self._show_summary()
        self._set_tip(
            self._tag("status_text"),
            f"#{issue_id} sent to {_plural(len(order_ids), 'WORK sink')} on {branch}",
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

    The repo URL is not a parameter; it arrives on the GH sink.
    """
    depth_tag = f"{tag_prefix}::max_depth"
    if not dpg.does_item_exist(depth_tag):
        return {}
    return {PARAM_MAX_DEPTH: str(_clamp_depth(dpg.get_value(depth_tag)))}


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
