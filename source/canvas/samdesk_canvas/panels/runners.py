"""Running graphs: the "graphs" tab of the Supervisor panel (#505).

Lists the graphs in the running set (``RUNNER:GRAPHS``) with each runner's
state, heartbeat age, members and their back-ends, and recent activity from
``RUNNER:EVENTS:<graph>``, and marks the one the canvas views. The human
starts, stops and reloads a graph (lifecycle requests on ``RUNNER:LIFECYCLE``,
runner.md "Lifecycle") and chooses the viewed graph.

Two halves:

- :func:`read_runners` reads Redis into a :class:`RunnersSnapshot`. No Dear
  PyGui; safe on a worker; never raises (Redis down is a snapshot with
  ``redis_ok=False``).
- :class:`RunnersView` is the tab. Its once-a-second read and every lifecycle
  request run on ``offload`` workers; results land on the frame thread. The
  frame never waits on Redis.

Choosing the viewed graph publishes ``CANVAS:VIEW`` (``graph``, ``path``) and
changes nothing else: no lifecycle request, nothing starts or stops
(runner.md: "Switching which graph the canvas shows sends nothing on any
stream"). :meth:`CanvasPanel.view_graph` serves it; until #504 that opens the
graph on the board, as the Graph menu does. The view learns which graph is
viewed from ``CANVAS:GRAPH``.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import offload
from samdesk_contracts.chrome import MUTED, STATUS_FAIL, STATUS_OFF, STATUS_OK, STATUS_WARN
from samdesk_contracts.node_runtime import heartbeat_key as node_heartbeat_key
from samdesk_contracts.pubsub import CANVAS_VIEW, STATUS, TONE_NOTE, TONE_OK, TONE_WARN
from samdesk_contracts.runner import protocol as rp
from samdesk_contracts.runner.requester import send_request
from samdesk_ui.layout import W_XS, tooltip

from samdesk_canvas.board.graph_model import available_graphs, graph_path_for_name

log = logging.getLogger("samdesk.canvas")

POLL_S = 1.0
ACTIVITY_LINES = 6
# Events read per graph to find ACTIVITY_LINES worth showing: member events
# (one per state publish) are skipped unless they report an error.
EVENT_SCAN = 60
BUTTON_W = 70  # the Supervisor panel's button width, so the two tabs line up

NOT_RESPONDING = "not responding"
REDIS_DOWN = "redis down"

_BUILDERS: Mapping[str, Callable[..., rp.Request]] = {
    "start": rp.lifecycle_start,
    "stop": rp.lifecycle_stop,
    "reload": rp.lifecycle_reload,
}


# --- reading Redis (no Dear PyGui) ------------------------------------------------


@dataclass(frozen=True)
class BackendLine:
    endpoint: str
    unique_id: str
    alive: bool


@dataclass(frozen=True)
class MemberLine:
    member_id: str
    node_name: str
    status: str  # rp.MEMBER_* or "" when the runner has not published the member
    backends: tuple[BackendLine, ...] = ()
    error: str = ""


@dataclass(frozen=True)
class RunnerRow:
    """One graph in the running set, as the panel shows it."""

    graph: str
    state: str  # heartbeat status (rp.GRAPH_*), NOT_RESPONDING, or rp.GRAPH_FAILED
    beat_age: Optional[float] = None  # seconds since the last beat; None without one
    runner_id: str = ""
    pid: Optional[int] = None
    detail: str = ""
    members: tuple[MemberLine, ...] = ()
    activity: tuple[str, ...] = ()  # newest first

    @property
    def responding(self) -> bool:
        return self.state not in (NOT_RESPONDING, rp.GRAPH_FAILED)


@dataclass(frozen=True)
class RunnersSnapshot:
    redis_ok: bool
    rows: tuple[RunnerRow, ...] = ()
    error: str = ""
    choices: tuple[str, ...] = field(default_factory=tuple)  # graph files that can be started

    def row(self, graph: str) -> Optional[RunnerRow]:
        for item in self.rows:
            if item.graph == graph:
                return item
        return None


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def _clock(entry_id: str) -> str:
    try:
        return time.strftime("%H:%M:%S", time.localtime(rp.entry_ms(entry_id) / 1000.0))
    except Exception:  # noqa: BLE001
        return "--:--:--"


def activity_line(entry_id: str, event: rp.Event) -> Optional[str]:
    """One recent-activity line, or None for an event not worth a line."""
    body = event.body
    at = _clock(entry_id)
    if event.type == rp.EV_STATUS:
        detail = f" · {body['detail']}" if body.get("detail") else ""
        return f"{at} {body['status']}{detail}"
    if event.type == rp.EV_DESIGN:
        return f"{at} design rev {body['rev']}"
    if event.type == rp.EV_WHEN:
        return f"{at} when {body['member_id'][:8]} {body['pin']}"
    if event.type == rp.EV_ERROR:
        who = body.get("member_id") or "runner"
        return f"{at} error {who[:8]} {body['code']} · {body['detail']}"
    if event.type == rp.EV_MEMBER:
        member: rp.MemberSnapshot = body["member"]
        if member.status == rp.MEMBER_ERROR or member.error:
            return f"{at} {member.node_name or member.member_id[:8]} error · {member.error}"
    return None


def _document_members(document: Mapping[str, Any]) -> list[tuple[str, str]]:
    """``(member_id, node_name)`` from a graph-file document, dict or list shaped."""
    raw = document.get("members") or {}
    items = raw.values() if isinstance(raw, Mapping) else raw
    out: list[tuple[str, str]] = []
    for item in items:
        if isinstance(item, Mapping) and item.get("member_id"):
            out.append((str(item["member_id"]), str(item.get("node_name") or "")))
    return sorted(out, key=lambda pair: (pair[1], pair[0]))


def _read_members(client: Any, graph: str, document: Mapping[str, Any]) -> tuple[MemberLine, ...]:
    lines: list[MemberLine] = []
    for member_id, node_name in _document_members(document):
        try:
            fields = client.hgetall(rp.member_key(graph, member_id)) or {}
            snap = rp.parse_member_snapshot(fields) if fields else None
        except rp.ProtocolError:
            snap = None
        if snap is None:
            lines.append(MemberLine(member_id, node_name, ""))
            continue
        backends = []
        for endpoint, uid in sorted(snap.backends.items()):
            alive = bool(uid) and bool(client.exists(node_heartbeat_key(uid)))
            backends.append(BackendLine(endpoint, uid, alive))
        lines.append(
            MemberLine(member_id, snap.node_name or node_name, snap.status, tuple(backends), snap.error)
        )
    return tuple(lines)


def _read_row(client: Any, graph: str) -> RunnerRow:
    beat: Optional[rp.Heartbeat] = None
    hb_fields = client.hgetall(rp.heartbeat_key(graph)) or {}
    if hb_fields:
        try:
            beat = rp.parse_heartbeat(hb_fields)
        except rp.ProtocolError:
            beat = None
    age: Optional[float] = None
    if beat is not None:
        ttl_ms = client.pttl(rp.heartbeat_key(graph))
        if isinstance(ttl_ms, int) and ttl_ms > 0:
            # Clock free: the runner refreshes EXPIRE 15 on every beat.
            age = max(0.0, round(rp.RUNNER_HEARTBEAT_TTL_SEC - ttl_ms / 1000.0, 1))

    snapshot: Optional[rp.GraphSnapshot] = None
    state_fields = client.hgetall(rp.state_key(graph)) or {}
    if state_fields:
        try:
            snapshot = rp.parse_graph_snapshot(state_fields)
        except rp.ProtocolError:
            snapshot = None

    activity: list[str] = []
    last_status: Optional[tuple[str, str]] = None
    for entry_id, fields in client.xrevrange(rp.events_stream(graph), count=EVENT_SCAN) or ():
        try:
            event = rp.parse_event(fields)
        except rp.ProtocolError:
            continue
        if event.type == rp.EV_STATUS and last_status is None:
            last_status = (event.body["status"], event.body.get("detail") or "")
        if len(activity) < ACTIVITY_LINES:
            line = activity_line(entry_id, event)
            if line:
                activity.append(line)

    detail = ""
    if beat is not None:
        state = beat.status
    elif (snapshot is not None and snapshot.status == rp.GRAPH_FAILED) or (
        last_status is not None and last_status[0] == rp.GRAPH_FAILED
    ):
        # The Supervisor gave up restarting it (runner.md, the restart policy).
        state = rp.GRAPH_FAILED
        detail = last_status[1] if last_status and last_status[0] == rp.GRAPH_FAILED else ""
    else:
        state = NOT_RESPONDING
    members = _read_members(client, graph, snapshot.document) if snapshot is not None else ()
    return RunnerRow(
        graph=graph,
        state=state,
        beat_age=age,
        runner_id=beat.runner_id if beat is not None else (snapshot.runner_id if snapshot else ""),
        pid=beat.pid if beat is not None else None,
        detail=detail,
        members=members,
        activity=tuple(activity),
    )


def read_runners(client: Any) -> RunnersSnapshot:
    """The running set with each runner's state. Never raises."""
    try:
        names = sorted(str(n) for n in (client.smembers(rp.GRAPHS_KEY) or ()))
    except Exception as exc:  # noqa: BLE001 - Redis down is a state, not a crash
        return RunnersSnapshot(False, error=_describe(exc))
    rows: list[RunnerRow] = []
    try:
        for name in names:
            try:
                graph = rp.check_graph(name)
            except rp.ProtocolError:
                continue
            rows.append(_read_row(client, graph))
    except Exception as exc:  # noqa: BLE001
        return RunnersSnapshot(False, error=_describe(exc))
    return RunnersSnapshot(True, tuple(rows))


def graph_choices() -> tuple[str, ...]:
    """Graph names in the graphs home (what a lifecycle ``start`` can name)."""
    names = []
    for path in available_graphs():
        try:
            names.append(rp.check_graph(Path(path).stem))
        except rp.ProtocolError:
            continue
    return tuple(sorted(set(names)))


def describe_reply(op: str, graph: str, reply: rp.Reply) -> tuple[str, str]:
    """``(text, tone)`` for a lifecycle reply, written for the human who pressed."""
    if reply.ok:
        result = reply.result if isinstance(reply.result, Mapping) else {}
        if op == "start":
            if result.get("started") is False:
                return f"{graph} already runs", TONE_NOTE
            rid = str(result.get("runner_id") or "")[:8]
            return f"started {graph}" + (f" · runner {rid}" if rid else ""), TONE_OK
        if op == "stop":
            if result.get("stopped") is False:
                return f"{graph} was not running", TONE_NOTE
            return f"stopped {graph}", TONE_OK
        return f"reloaded {graph}", TONE_OK
    if reply.error == rp.E_TIMEOUT:
        return f"{op} {graph}: no reply in time; the outcome is unknown, see the list", TONE_WARN
    if reply.error == rp.E_REDIS_DOWN:
        return f"{op} {graph}: {reply.detail}", TONE_WARN
    detail = f" · {reply.detail}" if reply.detail else ""
    return f"{op} {graph} refused: {reply.error}{detail}", TONE_WARN


# --- the tab ------------------------------------------------------------------------


def _beat_text(age: Optional[float]) -> str:
    return "no beat" if age is None else f"beat {age:.0f}s"


def row_label(item: RunnerRow, viewed: str) -> str:
    mark = ">" if item.graph == viewed else " "
    if item.responding:
        return f"{mark} {item.graph} · {item.state} · {_beat_text(item.beat_age)}"
    return f"{mark} {item.graph} · {item.state}"


def detail_text(item: RunnerRow) -> str:
    lines = [f"{item.graph}  {item.state}"]
    facts = [_beat_text(item.beat_age)]
    if item.pid:
        facts.append(f"pid {item.pid}")
    if item.runner_id:
        facts.append(f"runner {item.runner_id[:8]}")
    lines.append("  ".join(facts))
    if item.detail:
        lines.append(item.detail)
    if item.state == NOT_RESPONDING:
        lines.append("in the running set, but no heartbeat")
    lines.append("")
    lines.append(f"members ({len(item.members)})" if item.members else "members: none published")
    for member in item.members:
        status = member.status or "?"
        lines.append(f"  {member.node_name or member.member_id[:8]}  {status}")
        for backend in member.backends:
            lamp = "up" if backend.alive else "down"
            lines.append(f"    be {backend.endpoint} {backend.unique_id[:8]} {lamp}")
        if member.error:
            lines.append(f"    {member.error}")
    lines.append("")
    lines.append("activity" if item.activity else "activity: none yet")
    lines.extend(f"  {line}" for line in item.activity)
    return "\n".join(lines)


class RunnersView:
    """The running-graphs tab. ``build`` once, then ``on_frame`` every frame.

    Public API (also what tests drive):

    - :meth:`request` ``(op, graph)``: a lifecycle request on a worker.
    - :meth:`view` ``(graph)``: choose the viewed graph (publishes ``CANVAS:VIEW``).
    - :attr:`viewed`, :meth:`set_viewed_path`: which graph the canvas views.
    - :attr:`snapshot`: the last read; :meth:`poll` ``(force=True)`` reads now.
    """

    def __init__(
        self,
        *,
        publish: Callable[[str, Mapping[str, Any]], int],
        client_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._publish = publish
        self._client_factory = client_factory
        self._client: Any = None
        self._prefix = "runners"
        self._built = False
        self._polling = False
        self._last_poll = 0.0
        self._generation = 0
        self.snapshot = RunnersSnapshot(False, error="not read yet")
        self.read_once = False
        self.viewed = ""
        self.selected: Optional[str] = None
        self.in_flight: dict[str, str] = {}
        self.last_reply = ""

    # --- tags -----------------------------------------------------------------

    def tag(self, suffix: str) -> str:
        return f"{self._prefix}::{suffix}"

    # --- Redis ----------------------------------------------------------------

    def _redis(self) -> Any:
        """The client, made lazily on a worker (``redis_connect`` does not connect)."""
        if self._client is None:
            if self._client_factory is not None:
                self._client = self._client_factory()
            else:
                from samdesk_contracts.supervisor_client import redis_connect

                self._client = redis_connect()
        return self._client

    def _read(self) -> RunnersSnapshot:
        try:
            snap = read_runners(self._redis())
        except Exception as exc:  # noqa: BLE001
            snap = RunnersSnapshot(False, error=_describe(exc))
        try:
            choices = graph_choices()
        except Exception:  # noqa: BLE001 - an unreadable graphs home lists nothing
            choices = ()
        return RunnersSnapshot(snap.redis_ok, snap.rows, snap.error, choices)

    def poll(self, force: bool = False) -> None:
        """Re-read Redis. The timed read runs on a worker; ``force`` reads now
        (tests and explicit refreshes; bounded by the client's timeouts)."""
        now = time.monotonic()
        if force:
            self._last_poll = now
            self.apply(self._read())
            return
        if self._polling or (now - self._last_poll) < POLL_S:
            return
        self._last_poll = now
        self._polling = True
        born = self._generation

        def done(snap: RunnersSnapshot) -> None:
            self._polling = False
            if born == self._generation:
                self.apply(snap)

        def failed(_exc: BaseException) -> None:
            self._polling = False

        offload.submit(self._read, on_done=done, on_error=failed, name="runners-status")

    # --- lifecycle --------------------------------------------------------------

    def request(self, op: str, graph: str) -> bool:
        """Send lifecycle ``op`` for ``graph`` on a worker. False when not sent.

        One request per graph at a time: a second press while the first waits
        is refused (a start spawns a process; the reply can take seconds).
        The reply, a timeout ("outcome unknown"), or Redis down is reported on
        the status line and the tab, then the list is re-read.
        """
        graph = str(graph or "").strip()
        if op not in _BUILDERS:
            raise ValueError(f"unknown lifecycle op {op!r}")
        if not graph:
            self._report(f"{op}: choose a graph", TONE_WARN)
            return False
        if graph in self.in_flight:
            self._report(f"{op} {graph}: still waiting on {self.in_flight[graph]}", TONE_WARN)
            return False
        try:
            req = _BUILDERS[op](graph, sender="canvas")
        except rp.ProtocolError as exc:
            self._report(f"{op} {graph}: {exc.detail}", TONE_WARN)
            return False
        self.in_flight[graph] = op
        self._report(f"{op} {graph}…", TONE_NOTE)
        born = self._generation

        def work() -> rp.Reply:
            try:
                client = self._redis()
            except Exception as exc:  # noqa: BLE001
                return rp.reply_error(req.id, rp.E_REDIS_DOWN, f"Redis down; the request was not sent ({_describe(exc)})")
            return send_request(client, req)

        def done(reply: rp.Reply) -> None:
            self.in_flight.pop(graph, None)
            if born != self._generation:
                return
            text, tone = describe_reply(op, graph, reply)
            self._report(text, tone)
            self._last_poll = 0.0  # re-read on the next frame

        def failed(exc: BaseException) -> None:
            self.in_flight.pop(graph, None)
            if born == self._generation:
                self._report(f"{op} {graph}: {_describe(exc)}", TONE_WARN)

        offload.submit(work, on_done=done, on_error=failed, name=f"runner-{op}")
        self._refresh_buttons()
        return True

    # --- the viewed graph ---------------------------------------------------------

    def view(self, graph: str) -> bool:
        """Choose ``graph`` as the viewed graph. Starts and stops nothing."""
        graph = str(graph or "").strip()
        if not graph:
            self._report("view: choose a graph", TONE_WARN)
            return False
        self._publish(CANVAS_VIEW, {"graph": graph, "path": str(graph_path_for_name(graph))})
        return True

    def set_viewed_path(self, path: Any) -> None:
        stem = Path(str(path or "")).stem if path else ""
        if stem == self.viewed:
            return
        self.viewed = stem
        self._refresh()

    # --- display ---------------------------------------------------------------

    def _report(self, text: str, tone: str) -> None:
        self.last_reply = text
        self._publish(STATUS, {"text": text, "tone": tone})
        if dpg.does_item_exist(self.tag("reply")):
            dpg.set_value(self.tag("reply"), text)

    def apply(self, snap: RunnersSnapshot) -> None:
        self.snapshot = snap
        self.read_once = True
        if self.selected and snap.redis_ok and snap.row(self.selected) is None:
            self.selected = None
        self._refresh()

    def selected_row(self) -> Optional[RunnerRow]:
        """The clicked row; else the viewed graph's; else the first."""
        snap = self.snapshot
        for name in (self.selected, self.viewed):
            if name:
                item = snap.row(name)
                if item is not None:
                    return item
        return snap.rows[0] if snap.rows else None

    def _refresh_buttons(self) -> None:
        item = self.selected_row()
        busy = item is not None and item.graph in self.in_flight
        for suffix in ("view", "reload", "stop"):
            tag = self.tag(suffix)
            if dpg.does_item_exist(tag):
                # Viewing sends nothing, so it never waits on a lifecycle reply.
                dpg.configure_item(tag, enabled=item is not None and (suffix == "view" or not busy))
        start = self.tag("start")
        if dpg.does_item_exist(start):
            graph = self._start_choice()
            dpg.configure_item(start, enabled=bool(graph) and graph not in self.in_flight)

    def _start_choice(self) -> str:
        tag = self.tag("graph")
        if dpg.does_item_exist(tag):
            return str(dpg.get_value(tag) or "").strip()
        return self.viewed

    def _refresh(self) -> None:
        if not self._built:
            return
        snap = self.snapshot
        dot, summary = self.tag("redis_dot"), self.tag("summary")
        if dpg.does_item_exist(dot):
            dpg.configure_item(dot, color=STATUS_OK if snap.redis_ok else STATUS_FAIL)
        if dpg.does_item_exist(summary):
            if not self.read_once:
                text = "reading…"
            elif not snap.redis_ok:
                text = REDIS_DOWN
            else:
                quiet = sum(1 for r in snap.rows if not r.responding)
                text = f"running={len(snap.rows)}" + (f" · {quiet} not responding" if quiet else "")
            dpg.set_value(summary, text)
            color = STATUS_FAIL if not snap.redis_ok else (
                STATUS_WARN if any(not r.responding for r in snap.rows) else MUTED
            )
            dpg.configure_item(summary, color=color)
        viewed = self.tag("viewed")
        if dpg.does_item_exist(viewed):
            dpg.set_value(viewed, f"viewing {self.viewed}" if self.viewed else "viewing nothing")

        combo = self.tag("graph")
        if dpg.does_item_exist(combo):
            items = list(snap.choices)
            current = str(dpg.get_value(combo) or "")
            if self.viewed and self.viewed not in items:
                items.append(self.viewed)
            dpg.configure_item(combo, items=items)
            if not current or current not in items:
                dpg.set_value(combo, self.viewed if self.viewed in items else (items[0] if items else ""))

        listbox = self.tag("running")
        if dpg.does_item_exist(listbox):
            if not self.read_once:
                labels = ["(loading…)"]
            elif not snap.redis_ok:
                labels = [f"({REDIS_DOWN})"]
            else:
                labels = [row_label(r, self.viewed) for r in snap.rows] or ["(none running)"]
            dpg.configure_item(listbox, items=labels)
            item = self.selected_row()
            if item is not None and snap.redis_ok:
                dpg.set_value(listbox, row_label(item, self.viewed))

        detail = self.tag("detail")
        if dpg.does_item_exist(detail):
            item = self.selected_row()
            if not self.read_once:
                text = ""
            elif not snap.redis_ok:
                text = f"{REDIS_DOWN}: the running set cannot be read.\n{snap.error}".rstrip()
            elif item is None:
                text = "No graph runs. Choose a graph and press start."
            else:
                text = detail_text(item)
            dpg.set_value(detail, text)
            color = STATUS_FAIL if not snap.redis_ok else (
                STATUS_WARN if item is not None and not item.responding else MUTED
            )
            dpg.configure_item(detail, color=color)
        self._refresh_buttons()

    # --- callbacks ----------------------------------------------------------------

    def _on_select(self, sender=None, app_data=None, user_data=None) -> None:
        # A label is "<mark> <graph> · <state>…"; the age in it moves every
        # second, so the graph name is what identifies the row.
        name = str(app_data or "")[2:].split(" · ", 1)[0].strip()
        if self.snapshot.row(name) is not None:
            self.selected = name
        self._refresh()

    def _on_start(self, sender=None, app_data=None, user_data=None) -> None:
        self.request("start", self._start_choice())

    def _on_selected(self, op: str) -> None:
        item = self.selected_row()
        if item is None:
            self._report(f"{op}: no running graph selected", TONE_WARN)
            return
        if op == "view":
            self.view(item.graph)
        else:
            self.request(op, item.graph)

    def _on_choice(self, sender=None, app_data=None, user_data=None) -> None:
        self._refresh_buttons()

    # --- build / frame ---------------------------------------------------------------

    def build(self, parent: Any, *, tag_prefix: str, wrap: int = 260) -> None:
        self._prefix = tag_prefix
        with dpg.group(parent=parent):
            with dpg.group(horizontal=True):
                dpg.add_text("redis:")
                dpg.add_text("*", tag=self.tag("redis_dot"), color=STATUS_OFF)
                dpg.add_spacer(width=8)
                dpg.add_text("", tag=self.tag("summary"), color=MUTED, wrap=wrap - 80)
            dpg.add_text("", tag=self.tag("viewed"), color=MUTED)
            with dpg.group(horizontal=True):
                dpg.add_combo(
                    items=[], tag=self.tag("graph"), width=W_XS, callback=self._on_choice
                )
                tooltip(self.tag("graph"), "graph to start")
                dpg.add_button(
                    label="start", tag=self.tag("start"), width=BUTTON_W, callback=self._on_start
                )
                tooltip(self.tag("start"), "add the graph to the running set and start its runner")
            dpg.add_separator()
            dpg.add_text("running", color=MUTED)
            dpg.add_listbox(
                items=["(loading…)"],
                tag=self.tag("running"),
                num_items=4,
                width=-1,
                callback=self._on_select,
            )
            tooltip(self.tag("running"), "> marks the viewed graph")
            with dpg.group(horizontal=True):
                for op, tip in (
                    ("view", "show this graph on the canvas; starts and stops nothing"),
                    ("reload", "reload the graph file in its runner"),
                    ("stop", "stop the runner and its back-ends; leaves the running set"),
                ):
                    dpg.add_button(
                        label=op,
                        tag=self.tag(op),
                        width=BUTTON_W,
                        callback=lambda s=None, a=None, u=None, o=op: self._on_selected(o),
                    )
                    tooltip(self.tag(op), tip)
            dpg.add_text("", tag=self.tag("reply"), color=MUTED, wrap=wrap)
            dpg.add_separator()
            dpg.add_text("", tag=self.tag("detail"), color=MUTED, wrap=wrap)
        self._built = True
        self._refresh()

    def set_wrap(self, wrap: int) -> None:
        for suffix in ("reply", "detail"):
            tag = self.tag(suffix)
            if dpg.does_item_exist(tag):
                dpg.configure_item(tag, wrap=wrap)

    def on_frame(self) -> None:
        if self._built:
            self.poll()

    def shutdown(self) -> None:
        """Drop results still in flight; they would land on destroyed widgets."""
        self._generation += 1
        self._built = False
        self.in_flight.clear()
