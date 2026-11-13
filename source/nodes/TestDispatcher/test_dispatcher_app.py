"""Test Dispatcher — open pull requests, and a local skill to run on one.

The board lists every open pull on the cabled repo. The skill combo lists
``.cursor/skills`` in this checkout. Pressing a row publishes WHATWHY: the
repo is what, and the selected ``SKILL.md`` is why. The row leaves until the
next poll, which shows the pull again while GitHub still has it open.
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
import redis
from samdesk_contracts import (
    clear_fe_error,
    coerce_parameters,
    log_fe_error,
    redis_connect,
    resolve_redis_url,
    resolve_worktree_root,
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
from samdesk_contracts.chrome import FRAME, MUTED, STATUS_FAIL, STATUS_OK, STATUS_PENDING, STATUS_WARN
from samdesk_contracts.human_gate import (
    check_repo,
    list_open_prs,
    normalize_repo_url,
    parse_github_repo,
)
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import remote as remote_wire
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.work import (
    FIXES_PR_FIELD,
    WorkUndelivered,
    WorkUnrouted,
)
from samdesk_ui.zoom import scaled_size, snap_style

# Graph parameters this node recognizes; declared in parameters.yaml.
PARAM_SKILL = "SKILL"
PARAM_MAX_DEPTH = "MAX_DEPTH"

ROW_H = layout.ROW_H
DEFAULT_DEPTH = 2
MAX_DEPTH_LIMIT = 20
DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = 3 * ROW_H + layout.well_height(DEFAULT_DEPTH) + 4 * layout.ITEM_SPACING[1]

ELLIPSIS = "…"
_SKILL_FILE = "SKILL.md"

# A pull sent from this board stays off it while Redis shows a run or a queued
# order for it. Redis may know nothing for a while (the stage or factory is
# down), so a sent pull is held at most this long on that evidence alone.
INFLIGHT_TTL_SEC = 15 * 60

_LIVE: dict[str, "TestDispatcher"] = {}
_ROW_THEME = "TestDispatcher::row_theme"


def skills_root() -> Path:
    """``.cursor/skills`` in the checkout that owns this canvas."""
    return resolve_worktree_root() / ".cursor" / "skills"


def discover_skills(root: Path) -> dict[str, Path]:
    """``{name: SKILL.md}`` under ``root``. Names are relative directory paths."""
    base = Path(root)
    if not base.is_dir():
        return {}
    found: dict[str, Path] = {}
    for path in base.rglob(_SKILL_FILE):
        try:
            rel = path.relative_to(base)
        except ValueError:
            continue
        if any(part.startswith(".") or part == "__pycache__" for part in rel.parts):
            continue
        name = rel.parent.as_posix()
        if not name or name == ".":
            continue
        found[name] = path
    return dict(sorted(found.items()))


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


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _pull_number(*sources: Mapping[str, str]) -> Optional[int]:
    """The pull a run or WORK hash is about: ``fixes_pr``, else ``issue``."""
    for source in sources:
        for name in (FIXES_PR_FIELD, "issue"):
            raw = str(source.get(name) or "").strip().lstrip("#")
            if raw.isdigit() and int(raw) > 0:
                return int(raw)
    return None


def _repo_pair(*sources: Mapping[str, str]) -> Optional[tuple[str, str]]:
    """Lowercased ``(owner, repo)`` from ``repo_url`` or ``owner/name`` ``repo``."""
    for source in sources:
        parsed = parse_github_repo(str(source.get("repo_url") or ""))
        if parsed:
            return parsed[0].lower(), parsed[1].lower()
        slug = str(source.get("repo") or "").strip()
        if slug.count("/") == 1 and "://" not in slug:
            owner, name = slug.split("/")
            if owner and name:
                return owner.lower(), name.lower()
    return None


@dataclass
class InHand:
    """What Redis says is already working on pulls of one repo."""

    # ``(pull, skill)`` pairs with a live run or a remote-queue entry. An empty
    # skill means the order did not say which skill it was (any skill is held).
    held: set[tuple[int, str]]
    # Orders whose run is live, queued for a remote machine, or already over.
    live: set[str]
    queued: set[str]
    ended: set[str]

    def holds(self, number: int, skill: str) -> bool:
        return (number, skill) in self.held or (number, "") in self.held


def pulls_in_hand(client, owner: str, repo: str) -> InHand:
    """Pulls with a live ``CLOUDRUN`` / ``REMOTERUN`` or a ``CLOUDQUEUE`` order.

    A run that has a ``pr_url`` or a terminal status is over: a finished test
    run may be sent again. A run counts for the skill its WORK hash names;
    with no WORK hash it holds the pull for every skill.
    """
    wanted = (owner.lower(), repo.lower())
    held: set[tuple[int, str]] = set()
    live: set[str] = set()
    queued: set[str] = set()
    ended: set[str] = set()

    def note(source: Mapping[str, str], order_id: str) -> None:
        work = client.hgetall(work_wire.work_key(order_id)) if order_id else {}
        work = work or {}
        if _repo_pair(source, work) != wanted:
            return
        number = _pull_number(source, work)
        if number is not None:
            held.add((number, str(work.get("skill") or "").strip()))

    for prefix in (cloud_wire.CLOUDRUN_PREFIX, remote_wire.REMOTERUN_PREFIX):
        for key in client.scan_iter(match=f"{prefix}*", count=100):
            try:
                run = cloud_wire.parse_cloudrun(client.hgetall(key))
            except ValueError:
                continue
            if run["pr_url"] or run["status"] in cloud_wire.TERMINAL_STATUSES:
                ended.add(run["order_id"])
                continue
            live.add(run["order_id"])
            note(run, run["order_id"])
    for key in client.scan_iter(match=f"{remote_wire.CLOUDQUEUE_PREFIX}*", count=100):
        for order_id in remote_wire.parse_queue_ids(client.lrange(key, 0, -1)):
            queued.add(order_id)
            note({}, order_id)
    return InHand(held=held, live=live, queued=queued, ended=ended)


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


def _hide_pin_spacer(pin: str) -> None:
    for spacer in dpg.get_item_children(pin, 1) or ():
        dpg.configure_item(spacer, show=False)


@dataclass
class PullTicket:
    id: int
    name: str
    url: str
    branch: str
    base: str


class TestDispatcher:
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
        self._skills_root = skills_root()
        self._skill_paths: dict[str, Path] = {}
        self._skill = ""
        self._rows: dict[int, PullTicket] = {}
        # Sent from this board and not yet settled: ``(pull, skill)`` ->
        # (order ids, when sent on ``time.monotonic``). Guarded by ``_state_lock``.
        self._inflight: dict[tuple[int, str], tuple[tuple[str, ...], float]] = {}
        self._redis: Optional[redis.Redis] = None
        self.redis_url = resolve_redis_url()
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._row_layouts: dict[int, layout.LayoutScope] = {}
        self._zoom = 1.0
        saved = values.get(PARAM_SKILL, "").strip()
        self._index_skills(prefer=saved)
        self._connect_redis()

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def _index_skills(self, prefer: str = "") -> None:
        """Rescan the skills directory. ``prefer`` wins when that file exists."""
        self._skill_paths = discover_skills(self._skills_root)
        chosen = (prefer or self._skill).strip()
        if chosen in self._skill_paths:
            self._skill = chosen
        elif self._skill_paths:
            self._skill = next(iter(self._skill_paths))
        else:
            self._skill = ""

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
        """Fill the hosted node with the pull-request board."""
        self._root_tag = tag_prefix
        _ = width, height

        # layout.png draws the GH sink above the When sink, with the skill
        # combo and max depth beside the WHATWHY source. The When sink shares
        # the title row so that empty pin does not open a blank band.
        when_pin = add_when_pin(
            tag_prefix,
            role="in",
            node="TestDispatcher",
            on_pulse=self.poll_remote,
            caption="",
        )
        gh_pin = add_gh_pin(tag_prefix, role="in", node="TestDispatcher", caption="")
        whatwhy_pin = add_whatwhy_pin(
            tag_prefix, role="out", node="TestDispatcher", caption=""
        )
        for pin in (when_pin, gh_pin, whatwhy_pin):
            _hide_pin_spacer(pin)
        self._seat_poll_pin(when_pin)
        layout.tooltip(gh_pin, "gh sink")
        layout.tooltip(when_pin, "poll the remote")
        layout.tooltip(whatwhy_pin, "whatwhy")

        names = list(self._skill_paths)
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
                    tooltip="open pull requests on the cabled repo",
                )

            controls = dpg.add_group(parent=whatwhy_pin)
            dpg.bind_item_theme(controls, layout.node_body_theme())
            layout.list_row(
                controls,
                self._tag("skill_row"),
                [
                    (
                        "combo",
                        layout.FLEX,
                        self._tag("skill_combo"),
                        {
                            "items": names or [""],
                            "default_value": self._skill if self._skill in names else "",
                            "callback": self._on_skill_changed,
                            "tooltip": self._skill_tip(),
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
        self._poll_thread = threading.Thread(
            target=self._poll_loop, name="test-dispatcher-poll", daemon=True
        )
        self._poll_thread.start()

    def _evaluate(self, dt: float) -> None:
        _ = dt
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
        # clears pulls that belonged to the previous URL.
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

    def _on_skill_changed(self, sender, app_data, user_data=None) -> None:
        _ = user_data
        chosen = str(app_data or "").strip()
        if chosen not in self._skill_paths:
            if dpg.does_item_exist(sender):
                dpg.set_value(sender, self._skill)
            return
        self._skill = chosen
        self._set_tip(self._tag("skill_combo"), self._skill_tip())

    def _skill_tip(self) -> str:
        name = self._skill or "none"
        return f"{name}\nskill file sent with the pull request"

    def list_tickets(self) -> list[dict[str, str]]:
        """Open pulls on the board. ``id`` is what SEND_TICKET takes."""
        return [
            {
                "id": str(ticket.id),
                "title": ticket.name,
                "url": ticket.url,
                "branch": ticket.branch,
                "base": ticket.base,
            }
            for ticket in self._rows.values()
        ]

    def select_skill(self, name: str) -> bool:
        """Point the combo at ``name`` when that skill file is on disk."""
        chosen = (name or "").strip()
        self._index_skills()
        if chosen not in self._skill_paths:
            self._paint_skill_combo()
            return False
        self._skill = chosen
        self._paint_skill_combo()
        return True

    def send_ticket(self, ticket_id: object) -> bool:
        """Dispatch one id from LIST_TICKETS. Same path as the row button."""
        number = _ticket_id(ticket_id)
        if number is None or number not in self._rows or not self._rows[number].branch:
            return False
        return self._press(number)

    def poll_remote(self) -> None:
        """Fetch open pulls from the cabled gh remote.

        A WHEN cable calls this. The gh URL is copied here, on the UI
        thread, and the fetch runs once. Nothing polls on a timer.
        """
        self._sync_url_from_connection()
        self._index_skills()
        self._paint_skill_combo()
        self._wake.set()

    def _paint_skill_combo(self) -> None:
        tag = self._tag("skill_combo")
        if not dpg.does_item_exist(tag):
            return
        items = list(self._skill_paths) or [""]
        dpg.configure_item(tag, items=items)
        dpg.set_value(tag, self._skill if self._skill in items else "")
        self._set_tip(tag, self._skill_tip())

    def _clear_rows(self) -> None:
        for ticket_id in list(self._rows):
            self._remove_ticket(ticket_id)
        self._apply_layout()

    def _remove_ticket(self, ticket_id: int) -> None:
        row = self._tag(f"ticket_row_{ticket_id}")
        if dpg.does_item_exist(row):
            dpg.delete_item(row)
        self._rows.pop(ticket_id, None)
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
                log_fe_error("TestDispatcher", message, exc, instance=self._root_tag)
                self._ui_queue.put(("status", message, STATUS_FAIL, url))

    def _inflight_keys(self) -> set[tuple[int, str]]:
        with self._state_lock:
            return set(self._inflight)

    def _is_inflight(self, number: int) -> bool:
        """Whether this board already has an order out for ``number`` and the skill."""
        with self._state_lock:
            return (number, self._skill) in self._inflight

    def _remember_sent(self, number: int, skill: str, order_ids) -> None:
        with self._state_lock:
            self._inflight[(number, skill)] = (
                tuple(str(order_id) for order_id in order_ids),
                time.monotonic(),
            )

    def _settle_inflight(self, owner: str, repo: str) -> InHand | None:
        """Forget sent orders that ended or aged out; return what Redis holds.

        ``None`` when Redis cannot be read: sent orders then hold their pull
        until ``INFLIGHT_TTL_SEC``. An order is released when its run ended,
        when a settled row exists, or when nothing shows up in time.
        """
        client = self._redis
        hand: InHand | None = None
        if client is not None:
            try:
                hand = pulls_in_hand(client, owner, repo)
            except Exception:  # noqa: BLE001 - unreadable is the same as absent
                hand = None
        now = time.monotonic()
        with self._state_lock:
            entries = list(self._inflight.items())
        release: list[tuple[int, str]] = []
        for key, (order_ids, sent_at) in entries:
            if now - sent_at >= INFLIGHT_TTL_SEC:
                release.append(key)
                continue
            if hand is None:
                continue
            if any(oid in hand.live or oid in hand.queued for oid in order_ids):
                continue
            if any(oid in hand.ended for oid in order_ids) or self._settled(client, order_ids):
                release.append(key)
        if release:
            with self._state_lock:
                for key in release:
                    self._inflight.pop(key, None)
        return hand

    @staticmethod
    def _settled(client, order_ids) -> bool:
        try:
            return any(
                client.exists(cloud_wire.cloudsettled_key(oid)) for oid in order_ids
            )
        except (redis.RedisError, OSError):
            return False

    def _fetch_once(self) -> None:
        with self._state_lock:
            url = self._current_repo_url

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
        ok, err = check_repo(owner, repo)
        if not ok:
            self._ui_queue.put(("status", err or "Connection failed", STATUS_FAIL, url))
            return

        ok, pulls, err = list_open_prs(owner, repo)
        if not ok:
            self._ui_queue.put(("status", err or "Connection failed", STATUS_FAIL, url))
            return

        # A pull with an order in hand stays off the board, even though GitHub
        # still lists it open: a second click would start a second agent on
        # the same branch.
        hand = self._settle_inflight(owner, repo)
        sent = self._inflight_keys()
        skill = self._skill
        rows = [
            PullTicket(
                id=pr.number,
                name=pr.title,
                url=pr.url,
                branch=pr.branch,
                base=pr.base,
            )
            for pr in pulls
            if (pr.number, skill) not in sent
            and not (hand is not None and hand.holds(pr.number, skill))
        ]
        note = f"Connected — {_plural(len(rows), 'open PR')}"
        self._ui_queue.put(("status", note, STATUS_OK, url))
        self._ui_queue.put(("sync", rows, url))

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
            log_fe_error("TestDispatcher", text, instance=self._root_tag)
        else:
            clear_fe_error("TestDispatcher", instance=self._root_tag)

    def _visible_rows(self) -> int:
        """Rows the well reserves. MAX_DEPTH is claimed up front."""
        return self._max_depth

    def _on_depth_changed(self, sender, app_data, user_data=None) -> None:
        _ = user_data
        depth = _clamp_depth(app_data if app_data is not None else dpg.get_value(sender))
        self._max_depth = depth
        if dpg.does_item_exist(sender):
            dpg.set_value(sender, depth)
        self._apply_layout()

    def _apply_layout(self) -> None:
        scroll = self._tag("ticket_scroll")
        if dpg.does_item_exist(scroll):
            dpg.configure_item(
                scroll,
                width=scaled_size(layout.W_XL, self._zoom),
                height=layout.fitted_well_height(self._visible_rows(), self._zoom),
                show=True,
            )
        self._hold_depth()

    def _hold_depth(self) -> None:
        """Fill the rows MAX_DEPTH reserved that no pull is using."""
        scroll = self._tag("ticket_scroll")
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
        flex = layout.fitted_flex_width((layout.LAMP,), layout.W_XL, self._zoom)
        for ticket_id in self._rows:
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
        for ticket in self._rows.values():
            self._label_ticket(ticket)

    def _sync_tickets(self, rows: list[PullTicket]) -> None:
        # A listing fetched before a click can land after it. Do not bring a
        # pull back while an order for it is out.
        rows = [row for row in rows if not self._is_inflight(row.id)]
        live_ids = {row.id for row in rows}
        for ticket_id in list(self._rows):
            if ticket_id not in live_ids:
                self._remove_ticket(ticket_id)
        for row in rows:
            self._ensure_ticket_row(row)
        self._apply_layout()

    def _ensure_ticket_row(self, ticket: PullTicket) -> None:
        row_tag = self._tag(f"ticket_row_{ticket.id}")
        self._rows[ticket.id] = ticket
        if dpg.does_item_exist(row_tag):
            self._paint_ticket(ticket)
            return
        self._add_ticket_row(ticket)
        self._paint_ticket(ticket)

    def _add_ticket_row(self, ticket: PullTicket) -> None:
        parent = self._tag("ticket_scroll")
        if not dpg.does_item_exist(parent):
            return
        scope = layout.LayoutScope()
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
                        "tooltip": "orange: open · grey: no branch",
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
        self._add_tip(btn, self._row_tip(ticket))
        self._row_layouts[ticket.id] = scope
        if self._zoom != 1.0:
            scope.apply_zoom(self._zoom)
            self._fit_row_widths()

    def _lamp_color(self, ticket: PullTicket) -> tuple[int, int, int, int]:
        if not ticket.branch:
            return MUTED
        return STATUS_WARN

    def _paint_ticket(self, ticket: PullTicket) -> None:
        self._label_ticket(ticket)
        btn = self._tag(f"ticket_btn_{ticket.id}")
        if dpg.does_item_exist(btn):
            dpg.configure_item(btn, enabled=bool(ticket.branch))
        dot = self._tag(f"ticket_lamp_dot_{ticket.id}")
        if dpg.does_item_exist(dot):
            color = self._lamp_color(ticket)
            dpg.configure_item(dot, fill=color, color=color)
        self._set_tip(btn, self._row_tip(ticket))

    def _row_tip(self, ticket: PullTicket) -> str:
        lines = [f"#{ticket.id} {ticket.name}".strip()]
        if ticket.branch:
            base = f" → {ticket.base}" if ticket.base else ""
            lines.append(f"{ticket.branch}{base}")
        else:
            lines.append("no head branch")
        return "\n".join(lines)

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

    def _label_ticket(self, ticket: PullTicket) -> None:
        btn = self._tag(f"ticket_btn_{ticket.id}")
        if not dpg.does_item_exist(btn):
            return
        pad = (2 * layout.FRAME_PADDING[0] + 4) * float(self._zoom)
        btn_w = float(dpg.get_item_configuration(btn).get("width") or 0)
        label = self._fit(ticket.name, btn, max(1.0, btn_w - pad))
        dpg.configure_item(btn, label=label)

    def _read_skill(self) -> tuple[str, str, str]:
        """``(name, text, error)``. ``error`` is empty when the file has text."""
        name = (self._skill or "").strip()
        path = self._skill_paths.get(name)
        if not name or path is None:
            return "", "", "no skill"
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return name, "", "skill unreadable"
        if not text.strip():
            return name, "", "skill is empty"
        return name, text, ""

    def _on_ticket_pressed(self, sender, app_data, user_data: int) -> None:
        _ = sender, app_data
        self._press(user_data)

    def _press(self, number: int) -> bool:
        """Dispatch pull ``number``. True when an order went out."""
        ticket = self._rows.get(number)
        if ticket is None or not ticket.branch:
            return False

        name, text, err = self._read_skill()
        if err:
            self._set_status(err, STATUS_FAIL)
            return False

        if self._is_inflight(ticket.id):
            # Already sent with this skill and not settled. Never a second agent.
            self._remove_ticket(ticket.id)
            self._apply_layout()
            self._set_status(f"#{ticket.id} already in hand", STATUS_WARN)
            return False

        with self._state_lock:
            url = self._current_repo_url
        parsed = parse_github_repo(url)
        if not parsed:
            self._set_status("Unsupported URL", STATUS_FAIL)
            return False
        owner, repo = parsed
        repo_url = normalize_repo_url(url, owner, repo)

        # what is the repo. why is the skill file: the request the agent runs
        # on this pull's branch. WorkStage reads those two fields.
        contract = {
            "repo_url": repo_url,
            "what": repo_url,
            "ref": ticket.branch,
            "title": ticket.name,
            "instructions": text,
            "why": text,
            "auto_pr": True,
            "issue": str(ticket.id),
            # The order is a run on this pull, whatever its head branch is
            # called (a head named ``dev`` or ``main`` is still not a new pull).
            FIXES_PR_FIELD: str(ticket.id),
            "skill": name,
        }

        if self._redis is None:
            self._connect_redis()
        if self._redis is None:
            self._set_status("Redis unavailable", STATUS_FAIL)
            return False

        try:
            order_ids = dispatch_to_connected_sinks(
                self._redis, self._root_tag, contract, pin="whatwhy"
            )
        except WorkUndelivered as exc:
            self._set_status(f"Not delivered #{ticket.id}: {exc}", STATUS_FAIL)
            if exc.delivered:
                # Part of the dispatch landed: that order is in hand.
                self._remember_sent(ticket.id, name, exc.delivered)
                self._remove_ticket(ticket.id)
                self._apply_layout()
            return False
        except WorkUnrouted:
            self._set_status("no WHATWHY sink", STATUS_FAIL)
            return False
        except ValueError as exc:
            self._set_status(f"Cannot dispatch #{ticket.id}: {exc}", STATUS_FAIL)
            return False
        except redis.RedisError as exc:
            self._set_status(f"Redis publish failed: {exc}", STATUS_FAIL)
            self._redis = None
            return False

        self._remember_sent(ticket.id, name, order_ids)
        self._remove_ticket(ticket.id)
        self._apply_layout()
        self._set_status(
            f"Dispatched #{ticket.id} → {_plural(len(order_ids), 'WORK')}",
            STATUS_PENDING,
        )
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
    TestDispatcher(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def poll_remote(tag_prefix: str) -> None:
    """POLL_REMOTE. Fetch open pulls on the hosted node ``tag_prefix``."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return
    node.poll_remote()


def list_tickets(tag_prefix: str) -> list[dict[str, str]]:
    """LIST_TICKETS. Open pulls on the hosted board. Empty when nothing is hosted."""
    node = _LIVE.get(tag_prefix)
    return [] if node is None else node.list_tickets()


def send_ticket(tag_prefix: str, ticket_id: object) -> bool:
    """SEND_TICKET. Dispatch ``ticket_id`` from LIST_TICKETS."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.send_ticket(ticket_id)


def select_skill(tag_prefix: str, name: str) -> bool:
    """SELECT_SKILL. Point the skill combo at ``name``."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.select_skill(name)


def read_parameters(tag_prefix: str) -> dict[str, str]:
    """Current parameter values of the instance hosted under ``tag_prefix``.

    Reads the widgets rather than the instance's own fields, so what the graph
    captures is what the operator can see. The repo URL is not a parameter;
    it arrives on the GH sink.
    """
    skill_tag = f"{tag_prefix}::skill_combo"
    depth_tag = f"{tag_prefix}::max_depth"
    if not dpg.does_item_exist(skill_tag) or not dpg.does_item_exist(depth_tag):
        return {}
    skill = (dpg.get_value(skill_tag) or "").strip()
    return {
        PARAM_SKILL: skill,
        PARAM_MAX_DEPTH: str(_clamp_depth(dpg.get_value(depth_tag))),
    }


_PREVIEW_ROWS = {
    "one": [PullTicket(41, "Add widget tests", "", "cursor/add-widget-tests", "dev")],
    "many": [
        PullTicket(41, "Add widget tests", "", "cursor/add-widget-tests", "dev"),
        PullTicket(50, "Stream the logs", "", "cursor/stream-logs", "dev"),
        PullTicket(88, "Orphaned fork", "", "", "dev"),
    ],
    "long": [
        PullTicket(
            131,
            "Rework the supervisor so every node restarts after a canvas reload",
            "",
            "cursor/rework-supervisor-restart",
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
        node._ui_queue.put(("status", f"Connected — {_plural(len(rows), 'open PR')}", STATUS_OK))
        node._ui_queue.put(("sync", list(rows)))

    depth = max(DEFAULT_DEPTH, len(rows))
    return {"parameters": {PARAM_MAX_DEPTH: str(depth)}, "feed": feed}


def main() -> None:
    raise SystemExit(
        "Test Dispatcher FE is graph-hosted. Drop it from the SamDesk Catalog."
    )


if __name__ == "__main__":
    main()
