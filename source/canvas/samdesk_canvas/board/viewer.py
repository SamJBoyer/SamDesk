"""The board as a viewer of the selected graph's runner (#504).

``DisplayEngine`` owns one :class:`BoardViewer`. The viewer attaches a
:class:`samdesk_ui.runner_view.RunnerLink` to the viewed graph's runner and
keeps the board equal to the runner's live design (``RUNNER:STATE:<graph>``
``document``):

- **Views.** Each member's Dear PyGui view is built from the document record
  and bound to its member snapshot (a ``RunnerBinding``, because the link is
  bound while the board builds it). No node logic runs here.
- **Design edits** become design commands on ``RUNNER:DESIGN:<graph>``: a drop
  is ``add_member``, a delete ``remove_member``, a cable ``connect`` /
  ``disconnect``, a settled drag ``place``, Save ``save``, a module drop a run
  of ``add_member`` and ``connect``. The board does not change itself; the
  ``design`` event that follows does (:meth:`BoardViewer.apply`), as for an
  edit made anywhere else. A refused command goes to the status line.
- **Switching the view** closes the link and opens another: nothing is sent
  on any stream, so nothing starts or stops.
- **Lifecycle** (the Graph menu's Open and New, Delete) is the human's: Open
  and New send ``lifecycle start`` (``create`` for New) and then view the
  graph; Delete sends ``lifecycle stop`` before removing the file. Viewing from
  the graphs tab starts nothing (runner.md, "Viewing a graph that is not
  running").
- **Health.** A banner on the board says when the viewed graph is not
  running, its runner is not responding or has failed, or Redis is down. The
  canvas never falls back to running the logic itself.

Selection, zoom, pan, layout and the minimap stay in ``DisplayEngine``; they
never reach the runner.
"""

from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import offload, pubsub
from samdesk_contracts.chrome import STATUS_WARN, MUTED
from samdesk_contracts.graph_file import (
    GraphDocument,
    GraphError,
    atomic_write_json,
    read_graph_document,
)
from samdesk_contracts.runner import protocol as rp
from samdesk_contracts.runner.requester import send_request
from samdesk_ui import hit_test
from samdesk_ui.cables import pin_tag, split_pin_tag
from samdesk_ui.runner_view import (
    ATTACHING,
    NOT_RESPONDING,
    NOT_RUNNING,
    REDIS_DOWN,
    RunnerLink,
    bind_link,
    describe_reply,
)

from samdesk_canvas.board.cables import _saved_pin
from samdesk_canvas.board.graph_model import graphs_dir, remember_last_graph
from samdesk_canvas.board.samdesk_member import (
    NODE_EDITOR,
    SamDeskMember,
    hosted_node_tag,
)
from samdesk_canvas.board.samdesk_registry import get_fe_spec
from samdesk_canvas.board.theme import apply_theme_zoom

if TYPE_CHECKING:  # pragma: no cover
    from samdesk_canvas.board.display_engine import DisplayEngine

log = logging.getLogger("samdesk.canvas")

BANNER_LAYER = "graph_view_banner"
BANNER_INSET = (14.0, 10.0)
BANNER_SIZE = 15
# How long a shutdown save may wait for the runner's reply.
SHUTDOWN_SAVE_MS = 3000
# A new member's view waits this long for its first snapshot (the runner
# writes the member hash just after the design event), then is built anyway.
SNAPSHOT_WAIT_SEC = 2.0

CableKey = tuple[str, str, str, str]


def _forget_kept(graph: str) -> None:
    """Drop what an earlier graph of this name kept (``RUNNER:KEPT``) and the holds it left.

    A file written under a name must not inherit a deleted graph's held orders.
    Best effort: the holds also lapse by themselves when their holder is gone.
    """
    from samdesk_contracts.supervisor_client import redis_connect
    from samdesk_contracts.wire import work as work_wire

    client = redis_connect()
    try:
        escaped = "".join("\\" + ch if ch in "*?[]\\" else ch for ch in graph)
        keys = list(client.scan_iter(match=f"RUNNER:KEPT:{escaped}:*", count=200))
        if keys:
            client.delete(*keys)
        work_wire.release_holds(client, graph)
    except Exception:  # noqa: BLE001
        log.warning("Could not clear the kept state of %s", graph, exc_info=True)
    finally:
        client.close()


def _position(record: Mapping[str, Any]) -> tuple[float, float]:
    raw = record.get("position") or (0.0, 0.0)
    try:
        return float(raw[0]), float(raw[1])
    except (TypeError, ValueError, IndexError):
        return 0.0, 0.0


def _cable_key(src_tag: str, dst_tag: str) -> Optional[CableKey]:
    src = split_pin_tag(str(src_tag))
    dst = split_pin_tag(str(dst_tag))
    if src is None or dst is None:
        return None
    return (src[0], src[1], dst[0], dst[1])


def _connection_record(src_tag: str, dst_tag: str, kind: str) -> Optional[dict[str, Any]]:
    src = split_pin_tag(str(src_tag))
    dst = split_pin_tag(str(dst_tag))
    if src is None or dst is None:
        return None
    return {
        "src": {"member_id": src[0], "name": src[1], "role": "out"},
        "dst": {"member_id": dst[0], "name": dst[1], "role": "in"},
        "kind": kind,
    }


def banner_text(graph: str, liveness: str, detail: str = "") -> str:
    """What the board says about the viewed graph's runner; ``""`` while it runs."""
    if not graph:
        return "no graph viewed · Graph > Open starts one; Supervisor > graphs views a running one"
    if liveness == rp.GRAPH_RUNNING:
        return ""
    if liveness == ATTACHING:
        return f"{graph} · connecting to its runner…"
    if liveness == NOT_RUNNING:
        return f"{graph} is not running · start it from Supervisor > graphs, or Graph > Open"
    if liveness == NOT_RESPONDING:
        return f"{graph} · runner not responding · the board shows its last state"
    if liveness == rp.GRAPH_FAILED:
        return f"{graph} · runner failed · start it again from Supervisor > graphs"
    if liveness == REDIS_DOWN:
        return f"redis down · cannot reach the runner of {graph}"
    return f"{graph} · {liveness}" + (f" · {detail}" if detail else "")


class BoardViewer:
    """The viewer half of ``DisplayEngine`` (see the module docstring)."""

    def __init__(self, board: "DisplayEngine") -> None:
        self.board = board
        self.link: Optional[RunnerLink] = None
        self.graph = ""
        # The position each member had in the last document applied. A
        # document moves a node only when its position there changed, so a
        # drag in progress is not snapped back by an unrelated design event.
        self._doc_positions: dict[str, tuple[float, float]] = {}
        # member_id -> the design revision that carries our ``place`` (or
        # ``inf`` while it is in flight). Older documents leave it alone.
        self._placing: dict[str, float] = {}
        # member_id -> when to stop waiting for its first snapshot.
        self._waiting: dict[str, float] = {}
        self._banner_drawn: tuple[str, Any] = ("", None)
        self.lifecycle_busy = False
        self.last_note = ""

    # --- status ----------------------------------------------------------------

    def note(self, text: str, tone: str = pubsub.TONE_NOTE) -> None:
        self.last_note = text
        pubsub.publish(pubsub.STATUS, {"text": text, "tone": tone})

    def _report(self, text: str, tone: str = "warn") -> None:
        self.note(text, pubsub.TONE_WARN if tone == "warn" else pubsub.TONE_NOTE)

    @property
    def liveness(self) -> str:
        if self.link is None:
            return NOT_RUNNING if self.graph else ""
        return self.link.liveness

    # --- viewing ---------------------------------------------------------------

    def view(self, graph: str, path: Optional[Path] = None) -> None:
        """Show ``graph``: detach from the old runner, attach to this one. Sends nothing."""
        graph = rp.check_graph(graph)
        path = Path(path) if path else graphs_dir() / f"{graph}.json"
        self.detach()
        model = self.board.model
        model.path = path
        model.saves_blocked = ""
        model.runner_owns_file = True
        self.graph = graph
        link = RunnerLink(graph, report=self._report)
        self.link = link
        bind_link(link)
        link.start()
        try:
            remember_last_graph(path)
        except OSError as exc:
            log.warning("Could not record %s as the graph to view at boot: %s", path, exc)
        self.board._notify_graph_changed()

    def view_nothing(self) -> None:
        self.detach()
        self.graph = ""
        self.board._notify_graph_changed()

    def detach(self) -> None:
        """Stop viewing: close the link (nothing is sent) and clear the board."""
        link, self.link = self.link, None
        if link is not None:
            link.close()
        bind_link(None)
        self._clear_board()

    def _clear_board(self) -> None:
        board = self.board
        board.cables.reset()
        board.model.close_all()
        board._height_pads.clear()
        self._doc_positions.clear()
        self._placing.clear()
        self._waiting.clear()

    def shutdown(self) -> None:
        link, self.link = self.link, None
        if link is not None:
            link.close()
        bind_link(None)
        if dpg.does_item_exist(BANNER_LAYER):
            dpg.delete_item(BANNER_LAYER)

    # --- the frame ---------------------------------------------------------------

    def drain(self) -> None:
        """Apply what the link read since the last frame (the frame tick's only view work)."""
        link = self.link
        if link is not None:
            for update in link.drain():
                if link is not self.link:
                    break  # a callback switched the view
                self._update(update)
            if self.link is link and self._waiting and link.document is not None:
                now = time.monotonic()
                if any(link.snapshot(mid) is not None or now >= due for mid, due in self._waiting.items()):
                    self.apply(link.document)
        self._paint_banner()

    def _update(self, update: tuple) -> None:
        kind = update[0]
        if kind in ("attached", "design"):
            self.apply(update[1], first=(kind == "attached"))
        elif kind == "detached":
            self._clear_board()
            self.board._notify_graph_changed()
        elif kind == "when":
            bus = self.board.cables
            # The runner delivered this pulse; only the cable flash is ours.
            bus.flash(pin_tag(hosted_node_tag(update[1]), update[2], "out"))
        elif kind == "error":
            _, member_id, code, detail = update
            member = self.board.model.members.get(member_id)
            who = f"{member.name} " if member is not None else ""
            self.note(f"{self.graph}: {who}{code} — {detail}", pubsub.TONE_WARN)
        elif kind == "liveness":
            _, state, detail = update
            text = banner_text(self.graph, state, detail)
            if text:
                self.note(text, pubsub.TONE_WARN if state != ATTACHING else pubsub.TONE_NOTE)
            elif state == rp.GRAPH_RUNNING:
                self.note(f"viewing {self.graph}", pubsub.TONE_OK)

    # --- the document --------------------------------------------------------------

    def apply(self, snap: rp.GraphSnapshot, *, first: bool = False) -> None:
        """Make the board show ``snap.document``: members, positions, cables."""
        board = self.board
        model = board.model
        document = snap.document if isinstance(snap.document, Mapping) else {}
        records = document.get("members") or {}
        connections = list(document.get("connections") or ())
        if not isinstance(records, Mapping):
            records = {}
        changed = first
        for member_id in list(model.members):
            if member_id not in records:
                self._drop_member(member_id)
                changed = True
        for member_id in list(model.opaque_members):
            if member_id not in records:
                model.opaque_members.pop(member_id, None)
        added: list[SamDeskMember] = []
        for member_id, record in records.items():
            if not isinstance(record, Mapping):
                continue
            position = _position(record)
            member = model.members.get(member_id)
            if member is not None:
                self._follow_record(member, record, position, snap.rev)
            elif member_id in model.opaque_members:
                model.opaque_members[member_id] = dict(record)
            elif self._snapshot_pending(member_id):
                continue
            else:
                member = self._build_member(record)
                if member is None:
                    model.opaque_members[member_id] = dict(record)
                else:
                    model.members[member_id] = member
                    added.append(member)
                    changed = True
            self._doc_positions[member_id] = position
        model._member_order = list(records)
        for member in added:
            if self.link is not None:
                self.link.building = member.member_id
            try:
                member.open_on_graph(parent=NODE_EDITOR)
            finally:
                if self.link is not None:
                    self.link.building = ""
        if added:
            apply_theme_zoom(board.zoom)
            for member in added:
                board.apply_member_view(member)
            board.cables.apply_zoom_hooks(board.zoom)
        if self._reconcile_cables(connections):
            changed = True
        board._sync_ref_node()
        if changed:
            board._notify_graph_changed()

    def _snapshot_pending(self, member_id: str) -> bool:
        """True while a new member's first snapshot has not arrived (and its wait has not run out)."""
        link = self.link
        if link is None or link.snapshot(member_id) is not None:
            self._waiting.pop(member_id, None)
            return False
        due = self._waiting.setdefault(member_id, time.monotonic() + SNAPSHOT_WAIT_SEC)
        if time.monotonic() >= due:
            self._waiting.pop(member_id, None)
            return False
        return True

    def _follow_record(
        self, member: SamDeskMember, record: Mapping[str, Any], position: tuple[float, float], rev: int
    ) -> None:
        member.parameters = {str(k): str(v) for k, v in dict(record.get("parameters") or {}).items()}
        member.set_nickname(record.get("nickname"))
        waiting = self._placing.get(member.member_id)
        if waiting is not None:
            if rev < waiting:
                return
            self._placing.pop(member.member_id, None)
        if self._doc_positions.get(member.member_id) == position:
            return
        if (float(member.position[0]), float(member.position[1])) == position:
            return
        member.position = [position[0], position[1]]
        self.board.apply_member_view(member)
        self.board.cables.apply_zoom_hooks(self.board.zoom)

    def _build_member(self, record: Mapping[str, Any]) -> Optional[SamDeskMember]:
        node_name = str(record.get("node_name") or "")
        try:
            spec = get_fe_spec(node_name, parameters=record.get("parameters"))
        except Exception:  # noqa: BLE001 - a broken node must not stop the board
            log.exception("Node %r failed to load for graph %s", node_name, self.graph)
            spec = None
        if spec is None:
            log.warning("Graph %s has node %r, which this canvas cannot show", self.graph, node_name)
            return None
        try:
            return SamDeskMember.from_member_dict(dict(record), spec)
        except (TypeError, ValueError, KeyError, IndexError, AttributeError) as exc:
            log.warning("Member %s of %s cannot be shown: %s", record.get("member_id"), self.graph, exc)
            return None

    def _drop_member(self, member_id: str) -> None:
        board = self.board
        board.cables.forget_node(hosted_node_tag(member_id))
        member = board.model.members.pop(member_id, None)
        if member is not None:
            member.destroy_node()
        board._height_pads.pop(member_id, None)
        self._doc_positions.pop(member_id, None)
        self._placing.pop(member_id, None)
        self._waiting.pop(member_id, None)

    def _reconcile_cables(self, connections: list[Any]) -> bool:
        board = self.board
        cables = board.cables
        model = board.model
        hosted = set(model.members)
        wanted: dict[CableKey, tuple[str, str]] = {}
        opaque: list[dict[str, Any]] = []
        for conn in connections:
            if not isinstance(conn, Mapping):
                continue
            src_end = conn.get("src") or {}
            dst_end = conn.get("dst") or {}
            ends = (str(src_end.get("member_id") or ""), str(dst_end.get("member_id") or ""))
            if not all(end in hosted for end in ends):
                opaque.append(dict(conn))
                continue
            src = _saved_pin(dict(src_end), "out")
            dst = _saved_pin(dict(dst_end), "in")
            key = _cable_key(src, dst)
            if key is None or not (dpg.does_item_exist(src) and dpg.does_item_exist(dst)):
                opaque.append(dict(conn))
                continue
            wanted[key] = (src, dst)
        have: dict[CableKey, Any] = {}
        for item, link in list(cables.links.items()):
            key = _cable_key(link.src, link.dst)
            if key is not None:
                have[key] = item
        changed = False
        for key, item in have.items():
            if key not in wanted:
                cables._forget_link(item)
                if dpg.does_item_exist(item):
                    dpg.delete_item(item)
                changed = True
        for key, (src, dst) in wanted.items():
            if key not in have:
                cables.on_link(cables.editor, (src, dst))
                changed = True
        model.connections = cables.export_connections()
        model.opaque_connections = opaque
        return changed

    # --- design commands -----------------------------------------------------------

    def _design(
        self,
        request: rp.Request,
        what: str,
        on_ok: Optional[Callable[[rp.Reply], None]] = None,
        on_fail: Optional[Callable[[rp.Reply], None]] = None,
    ) -> bool:
        link = self.link
        if link is None:
            self.note(f"{what}: no graph is viewed", pubsub.TONE_WARN)
            return False

        def replied(reply: rp.Reply) -> None:
            if reply.ok:
                if on_ok is not None:
                    on_ok(reply)
                return
            self.note(describe_reply(what, reply), pubsub.TONE_WARN)
            if on_fail is not None:
                on_fail(reply)

        link.design(request, replied)
        return True

    def _check_viewing(self, what: str) -> bool:
        if self.link is None or not self.graph:
            self.note(f"{what}: no graph is viewed", pubsub.TONE_WARN)
            return False
        return True

    def member_record(
        self,
        name: str,
        *,
        position: tuple[float, float],
        parameters: Optional[Mapping[str, str]] = None,
        nickname: Optional[str] = None,
        data: Optional[Mapping[str, Any]] = None,
    ) -> dict[str, Any]:
        """A new member's graph record (fresh ``member_id``). ``KeyError`` when the node is not installed."""
        spec = get_fe_spec(name, parameters=parameters)
        if spec is None:
            raise KeyError(f"Unknown SamDesk FE node: {name}")
        member = SamDeskMember(
            spec,
            member_id=str(uuid.uuid4()),
            position=(float(position[0]), float(position[1])),
            parameters=parameters,
            data=dict(data or {}),
        )
        member.set_nickname(nickname)
        return member.to_member_dict()

    def add_node(
        self,
        name: str,
        *,
        position: tuple[float, float],
        parameters: Optional[Mapping[str, str]] = None,
        nickname: Optional[str] = None,
    ) -> str:
        """``add_member``. Returns the new member id; the node appears with the design event."""
        record = self.member_record(name, position=position, parameters=parameters, nickname=nickname)
        if not self._check_viewing(f"add {name}"):
            return ""
        self._design(rp.design_add_member(self.graph, record, sender="canvas"), f"add {name}")
        return str(record["member_id"])

    def remove_members(self, member_ids: Iterable[str]) -> list[str]:
        """``remove_member`` for each member on the board (the runner releases its back-ends)."""
        sent: list[str] = []
        for member_id in member_ids:
            member = self.board.model.members.get(member_id)
            if member is None or member_id in sent:
                continue
            if not self._check_viewing(f"remove {member.name}"):
                break
            self._design(
                rp.design_remove_member(self.graph, member_id, sender="canvas"),
                f"remove {member.name}",
            )
            sent.append(member_id)
        return sent

    def plan_link(self, app_data: Any) -> tuple[Optional[tuple[str, str, str]], str]:
        """The cable a drag asks for, checked as the canvas checks it: ``((src, dst, kind), note)``."""
        from samdesk_ui.cables import ADDRESSING_KINDS, kinds_compatible, orient_ends, pin_is_live

        cables = self.board.cables
        try:
            a, b = app_data
        except (TypeError, ValueError):
            return None, "blocked — connect an output to an input"
        src, dst = cables.pin_id(a), cables.pin_id(b)
        if not (dpg.does_item_exist(src) and dpg.does_item_exist(dst)):
            return None, "blocked — pin missing"
        oriented = orient_ends(src, dst, dpg.get_item_user_data(src), dpg.get_item_user_data(dst))
        if oriented is None:
            return None, "blocked — connect an output to an input"
        src, dst, src_meta, dst_meta = oriented
        if not pin_is_live(src_meta) or not pin_is_live(dst_meta) or not kinds_compatible(src_meta, dst_meta):
            return None, f"blocked — {src_meta.get('kind')} cannot feed a {dst_meta.get('kind')} pin"
        kind = str(src_meta["kind"])
        ends = f"{src_meta.get('node')}.{src_meta.get('name')}  →  {dst_meta.get('node')}.{dst_meta.get('name')}"
        if kind in ADDRESSING_KINDS and cables._has_pair(src, dst):
            return None, f"already linked  {ends}"
        return (src, dst, kind), f"linked  {ends}"

    def connect_pins(self, app_data: Any) -> str:
        """A cable drag: ``connect`` (the cable appears with the design event). Returns the note."""
        planned, note = self.plan_link(app_data)
        if planned is None:
            return note
        src, dst, kind = planned
        record = _connection_record(src, dst, kind)
        if record is None or not self._check_viewing("cable"):
            return "blocked — pin missing"
        self._design(
            rp.design_connect(self.graph, record, sender="canvas"),
            "cable",
            on_ok=lambda _reply, note=note: self.note(note),
        )
        return note

    def cut_cable(self, item: Any) -> str:
        """Cut a cable widget's cable: ``disconnect``. Returns the note."""
        link = self.board.cables.links.get(item)
        if link is None:
            return "cable cut"
        record = _connection_record(link.src, link.dst, link.kind)
        if record is None or not self._check_viewing("cut cable"):
            return "cable cut"
        self._design(rp.design_disconnect(self.graph, record, sender="canvas"), "cut cable")
        return "cable cut"

    def place(self, member: SamDeskMember) -> None:
        """A drag settled: ``place`` with the member's world position and size."""
        if self.link is None or member.member_id not in self.board.model.members:
            return
        position = (float(member.position[0]), float(member.position[1]))
        member_id = member.member_id
        self._placing[member_id] = float("inf")

        def done(reply: rp.Reply) -> None:
            if member_id not in self._placing:
                return
            try:
                rev = int((reply.result or {}).get("rev", 0)) if reply.ok else -1
            except (TypeError, ValueError, AttributeError):
                rev = -1
            if reply.ok and (reply.result or {}).get("changed"):
                self._placing[member_id] = float(rev)
            else:
                self._placing.pop(member_id, None)

        self._design(
            rp.design_place(
                self.graph, member_id, position, size=(float(member.width), float(member.height)), sender="canvas"
            ),
            f"move {member.name}",
            on_ok=done,
            on_fail=done,
        )
        self._doc_positions[member_id] = position

    def set_parameters(self, member_id: str, values: Mapping[str, Any]) -> dict[str, str]:
        """``set_parameters`` for one member. Returns its parameters as they will read."""
        member = self.board.model.members.get(member_id)
        if member is None:
            raise KeyError(member_id)
        clean = {str(k): str(v) for k, v in dict(values).items()}
        merged = dict(member.parameters)
        merged.update(clean)
        if clean and self._check_viewing(f"{member.name} parameters"):
            self._design(
                rp.design_set_parameters(self.graph, member_id, clean, sender="canvas"),
                f"{member.name} parameters",
            )
        return merged

    def save(self, on_ok: Optional[Callable[[rp.Reply], None]] = None) -> bool:
        """``save``: the runner captures every model's parameters and writes the file."""
        if not self._check_viewing("save"):
            return False
        graph = self.graph

        def saved(reply: rp.Reply) -> None:
            if on_ok is not None:
                on_ok(reply)
            else:
                self.note(f"saved {graph}", pubsub.TONE_OK)

        self.note(f"saving {graph}…")
        return self._design(rp.design_save(graph, sender="canvas"), f"save {graph}", on_ok=saved)

    def save_now(self, timeout_ms: int = SHUTDOWN_SAVE_MS) -> bool:
        """``save`` and wait for the reply on this thread (shutdown only; never the frame)."""
        if self.link is None or not self.graph:
            return False
        try:
            from samdesk_contracts.supervisor_client import redis_connect

            client = redis_connect()
        except Exception:  # noqa: BLE001
            return False
        try:
            reply = send_request(client, rp.design_save(self.graph, sender="canvas", timeout_ms=timeout_ms))
        finally:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
        if not reply.ok:
            log.warning("Save of %s at shutdown: %s", self.graph, describe_reply("save", reply))
        return reply.ok

    def save_as(self, path: Path) -> None:
        """Write a copy of the viewed graph's live design to ``path`` (after a ``save``).

        The copy is not started: it shares the original's member ids, and
        two running graphs cannot hold the same member's back-end
        (runner.md, ``ensure`` ``conflict``). Open it to run it.
        """
        target = Path(path)
        if not self._check_viewing("save as"):
            return
        graph = self.graph

        def copy(_reply: rp.Reply) -> None:
            def read_and_write() -> str:
                from samdesk_contracts.supervisor_client import redis_connect

                client = redis_connect()
                try:
                    fields = client.hgetall(rp.state_key(graph))
                finally:
                    client.close()
                if not fields:
                    raise GraphError(f"{graph} is not running; nothing to copy")
                document = rp.parse_graph_snapshot(fields).document
                atomic_write_json(target, dict(document))
                _forget_kept(target.stem)
                return target.stem

            offload.submit(
                read_and_write,
                on_done=lambda stem: (
                    self.note(f"saved a copy as {stem} (not running; open it to run it)", pubsub.TONE_OK),
                    self.board._notify_graph_changed(),
                ),
                on_error=lambda exc: self.note(f"save as {target.name}: {exc}", pubsub.TONE_WARN),
                name="viewer.save_as",
            )

        self.save(on_ok=copy)

    def drop_module(self, document: GraphDocument, origin: tuple[float, float]) -> int:
        """A module drop: ``add_member`` for each node (fresh ids), then ``connect`` its cables."""
        if not self._check_viewing("module"):
            return 0
        new_ids: dict[str, str] = {}
        for old_id, record in document.members.items():
            name = str(record.get("node_name") or "")
            offset = record.get("position") or (0.0, 0.0)
            try:
                fresh = self.member_record(
                    name,
                    position=(origin[0] + float(offset[0]), origin[1] + float(offset[1])),
                    parameters=record.get("parameters"),
                    nickname=record.get("nickname"),
                    data=dict(record.get("data") or {}),
                )
            except KeyError:
                log.warning("Module references node %r, which is not installed — skipping", name)
                continue
            new_ids[old_id] = str(fresh["member_id"])
            self._design(rp.design_add_member(self.graph, fresh, sender="canvas"), f"add {name}")
        for conn in document.connections:
            src, dst = conn["src"]["member_id"], conn["dst"]["member_id"]
            if src not in new_ids or dst not in new_ids:
                continue
            record = {
                "src": {**conn["src"], "member_id": new_ids[src]},
                "dst": {**conn["dst"], "member_id": new_ids[dst]},
                "kind": conn["kind"],
            }
            self._design(rp.design_connect(self.graph, record, sender="canvas"), "module cable")
        return len(new_ids)

    # --- lifecycle (the human's Graph menu) ------------------------------------------

    def _lifecycle(self, request: rp.Request, what: str, then: Callable[[rp.Reply], None]) -> bool:
        if self.lifecycle_busy:
            self.note(f"{what}: wait for the last request to finish", pubsub.TONE_WARN)
            return False
        self.lifecycle_busy = True

        def ask() -> rp.Reply:
            from samdesk_contracts.supervisor_client import redis_connect

            try:
                client = redis_connect()
            except Exception as exc:  # noqa: BLE001
                return rp.reply_error(request.id, rp.E_REDIS_DOWN, f"Redis down; the request was not sent ({exc})")
            try:
                return send_request(client, request)
            finally:
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass

        def done(reply: rp.Reply) -> None:
            self.lifecycle_busy = False
            if not reply.ok:
                self.note(describe_reply(what, reply), pubsub.TONE_WARN)
                return
            then(reply)

        def failed(exc: BaseException) -> None:
            self.lifecycle_busy = False
            self.note(f"{what}: {exc}", pubsub.TONE_WARN)

        self.note(f"{what}…")
        offload.submit(ask, on_done=done, on_error=failed, name="viewer.lifecycle")
        return True

    def _graph_name(self, path: Path) -> str:
        """The runner's name for a graph file, which must be in the graphs home."""
        target = Path(path)
        home = graphs_dir()
        try:
            inside = target.resolve().parent == home.resolve()
        except OSError:
            inside = target.parent == home
        if not inside:
            raise GraphError(
                f"{target.name}: graph runners load graphs from {home}; copy the file there to open it"
            )
        try:
            return rp.check_graph(target.stem)
        except rp.ProtocolError as exc:
            raise GraphError(f"{target.name}: {exc.detail}") from exc

    def open_graph(self, path: Path) -> bool:
        """Graph > Open: ``lifecycle start`` (an explicit human action), then view it.

        ``GraphError`` when the file is not a graph or is outside the graphs
        home; the viewed graph is untouched then.
        """
        target = Path(path)
        graph = self._graph_name(target)
        read_graph_document(target)
        return self._lifecycle(
            rp.lifecycle_start(graph, sender="canvas"),
            f"start {graph}",
            lambda _reply: self.view(graph, target),
        )

    def new_graph(self, path: Path) -> bool:
        """Graph > New: ``lifecycle start`` with ``create`` (the Supervisor writes the empty file), then view it."""
        target = Path(path)
        if target.exists():
            raise GraphError(f"{target.name}: already exists")
        graph = self._graph_name(target)
        return self._lifecycle(
            rp.lifecycle_start(graph, create=True, sender="canvas"),
            f"new {graph}",
            lambda _reply: self.view(graph, target),
        )

    def delete_graph(self, choose_next: Callable[[], Optional[Path]]) -> bool:
        """Graph > Delete: ``lifecycle stop`` the viewed graph, delete its file, view another."""
        if not self.graph:
            raise GraphError("no graph is viewed")
        graph = self.graph
        doomed = self.board.model.path

        def stopped(_reply: rp.Reply) -> None:
            try:
                Path(doomed).unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                self.note(f"{Path(doomed).name}: cannot delete ({exc})", pubsub.TONE_WARN)
                return
            nxt = choose_next()
            if nxt is None:
                self.view_nothing()
            else:
                self.view(nxt.stem, nxt)
            self.note(f"deleted {graph}", pubsub.TONE_OK)

        return self._lifecycle(rp.lifecycle_stop(graph, forget=True, sender="canvas"), f"stop {graph}", stopped)

    # --- the banner --------------------------------------------------------------------

    def banner(self) -> str:
        link = self.link
        if link is None:
            return banner_text(self.graph, NOT_RUNNING if self.graph else "")
        return banner_text(self.graph, link.liveness, link.liveness_detail)

    def _paint_banner(self) -> None:
        text = self.banner()
        rect = hit_test.screen_rect(hit_test.item_state("graph_editor_host"))
        key = (text, None if rect is None else (round(rect[0]), round(rect[1])))
        if key == self._banner_drawn and dpg.does_item_exist(BANNER_LAYER):
            return
        self._banner_drawn = key
        if not dpg.does_item_exist(BANNER_LAYER):
            dpg.add_viewport_drawlist(tag=BANNER_LAYER, front=True)
        else:
            dpg.delete_item(BANNER_LAYER, children_only=True)
        if not text or rect is None:
            return
        color = MUTED if (self.link is not None and self.link.liveness == ATTACHING) else STATUS_WARN
        dpg.draw_text(
            (rect[0] + BANNER_INSET[0], rect[1] + BANNER_INSET[1]),
            text,
            color=color,
            size=BANNER_SIZE,
            parent=BANNER_LAYER,
        )
