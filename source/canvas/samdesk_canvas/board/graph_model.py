"""Graph load/save and the in-memory graph document.

A **graph** is what SamDesk boots from: which nodes sit on the board, where they
sit, the parameters each one starts with, and the typed cables between them.
Graphs are plain ``.json`` files and do not have to be named ``graph.json``, so
the graph bar can be pointed at any file — reading one is therefore a
validation step (``read_graph_document``) that raises :class:`GraphError`, never
a bare ``json.load``.

Persistence is ``{"members": {member_id: {...}}, "connections": [...]}``.
Older files without ``connections`` still load (as an empty cable list).
A save writes a temp file in the same directory and replaces the graph, so a
crash or a failed dump leaves the previous file intact. A member whose node is
not installed is not hosted, but its record and its cables stay in the model
as opaque data and are written back unchanged.
"""

from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional
from uuid import uuid4

from samdesk_ui.cables import PIN_KINDS

from samdesk_contracts.paths import resolve_worktree_root

from samdesk_canvas.board.samdesk_member import TYPE_DISCRIMINATOR, SamDeskMember
from samdesk_canvas.board.samdesk_registry import get_fe_spec

log = logging.getLogger("samdesk.canvas")

# The checkout that holds graphs/ (the parent of source/).
PROJECT_ROOT = resolve_worktree_root()
GRAPHS_DIR = PROJECT_ROOT / "graphs"
DEFAULT_GRAPH_PATH = GRAPHS_DIR / "default.json"
GRAPH_SUFFIX = ".json"
# Pointer at the last open graph (same idea as output/logs/CURRENT). Not a graph file.
CURRENT_FILENAME = "CURRENT"
ENV_GRAPHS_ROOT = "SAMDESK_GRAPHS_ROOT"


def graphs_dir() -> Path:
    """Graphs home at call time: ``SAMDESK_GRAPHS_ROOT`` when set, else ``GRAPHS_DIR``.

    Reading the env on every call (not at import) lets tests fence the pointer
    without rewriting the module constant, while monkeypatching ``GRAPHS_DIR``
    still works when the env var is unset.
    """
    env = (os.environ.get(ENV_GRAPHS_ROOT) or "").strip()
    if env:
        return Path(env).expanduser()
    return GRAPHS_DIR


def graph_choice_label(path: Path) -> str:
    """Stem for a file in the graphs home; full path for one opened from elsewhere.

    Compare against ``graphs_dir()``, not the ``GRAPHS_DIR`` constant, so a
    ``SAMDESK_GRAPHS_ROOT`` fence still gets short combo labels. Resolve both
    sides: ``Graphs/CURRENT`` stores a resolved path.
    """
    candidate = Path(path)
    home = graphs_dir()
    try:
        inside = candidate.resolve().parent == home.resolve()
    except OSError:
        inside = candidate.parent == home
    return candidate.stem if inside else str(candidate)


def default_graph_path() -> Path:
    """``default.json`` under the active graphs home."""
    env = (os.environ.get(ENV_GRAPHS_ROOT) or "").strip()
    if env:
        return graphs_dir() / "default.json"
    return DEFAULT_GRAPH_PATH


class GraphError(Exception):
    """The file is not a usable graph. The message is shown in the graph bar."""


@dataclass
class GraphDocument:
    """Validated graph file: members by id plus typed cables."""

    members: dict[str, dict[str, Any]]
    connections: list[dict[str, Any]] = field(default_factory=list)


def available_graphs(directory: Optional[Path] = None) -> list[Path]:
    """Every ``.json`` file in the graphs directory, alphabetically."""
    root = Path(directory) if directory else graphs_dir()
    try:
        return sorted(p for p in root.glob(f"*{GRAPH_SUFFIX}") if p.is_file())
    except OSError:
        return []


def graph_path_for_name(name: str, directory: Optional[Path] = None) -> Path:
    """Resolve a typed-in graph name to a path inside the graphs directory."""
    root = Path(directory) if directory else graphs_dir()
    stem = Path(str(name).strip()).stem or "graph"
    return root / f"{stem}{GRAPH_SUFFIX}"


def last_graph_pointer_path() -> Path:
    return graphs_dir() / CURRENT_FILENAME


def remember_last_graph(path: Path) -> None:
    """Atomically record ``path`` as the graph to open on the next boot.

    A graph inside the graphs home is stored relative to it (``game.json``), so
    the container (``/workspace/graphs``) and the Windows host (``C:\\...``),
    which share this file, do not overwrite each other's absolute path. A graph
    opened from elsewhere is stored as an absolute path.
    """
    root = graphs_dir()
    root.mkdir(parents=True, exist_ok=True)
    pointer = last_graph_pointer_path()
    resolved = Path(path).resolve()
    try:
        stored = resolved.relative_to(root.resolve()).as_posix()
    except ValueError:
        stored = str(resolved)
    payload = {"path": stored}
    tmp = root / f"{CURRENT_FILENAME}.tmp"
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(pointer)


def _pointer_candidates(raw: str) -> list[Path]:
    """Where a ``CURRENT`` value may live on this machine, best guess first.

    Relative values are under the graphs home. An absolute value is tried as
    written, then by its basename in the graphs home: the other side of the
    container / host split wrote it. The basename is split on both separators
    because POSIX ``Path`` does not treat a Windows backslash as one.
    """
    home = graphs_dir().resolve()
    found: list[Path] = []
    candidate = Path(raw)
    # Absolute on either side: ``/workspace/...`` is not absolute to Windows
    # ``Path``, nor ``C:\...`` to POSIX.
    foreign = raw.startswith(("/", "\\")) or (len(raw) > 2 and raw[1] == ":" and raw[2] in "/\\")
    if candidate.is_absolute() or foreign:
        found.append(candidate)
        base = raw.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        if base:
            found.append(home / base)
    else:
        joined = (home / raw.replace("\\", "/")).resolve()
        try:
            joined.relative_to(home)
        except ValueError:
            return []
        found.append(joined)
    return found


def read_last_graph_path() -> Optional[Path]:
    """Return the last-open graph if ``graphs/CURRENT`` still points at a usable file.

    A pointer that exists but cannot be used is logged, since boot then opens
    ``default.json`` and the next ``remember_last_graph`` overwrites it.
    """
    pointer = last_graph_pointer_path()
    if not pointer.is_file():
        return None

    def unusable(reason: str) -> None:
        log.warning(
            "%s is not usable (%s); opening %s instead",
            pointer,
            reason,
            default_graph_path().name,
        )

    try:
        text = pointer.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        unusable(f"cannot read: {exc}")
        return None
    if not text:
        unusable("empty")
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        unusable("not valid JSON")
        return None
    if not isinstance(data, dict):
        unusable("not an object")
        return None
    raw = str(data.get("path") or "").strip()
    if not raw:
        unusable("no path")
        return None
    for candidate in _pointer_candidates(raw):
        if not candidate.is_file():
            continue
        if not is_graph_file(candidate):
            unusable(f"{candidate} is not a valid graph")
            return None
        return candidate
    unusable(f"{raw} does not exist here")
    return None


def boot_graph_path() -> Path:
    """Graph to open at canvas start: last open if still valid, else ``default.json``."""
    return read_last_graph_path() or default_graph_path()


def read_graph_document(path: Any) -> GraphDocument:
    """Validate ``path`` as a graph and return members plus connections.

    Raises :class:`GraphError` with a message worth showing an operator who just
    picked the wrong ``.json``.
    """
    file_path = Path(path)
    label = file_path.name

    try:
        text = file_path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise GraphError(f"{label}: no such file") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise GraphError(f"{label}: cannot read ({exc})") from exc

    try:
        document = json.loads(text or "{}")
    except json.JSONDecodeError as exc:
        raise GraphError(f"{label}: not valid JSON (line {exc.lineno})") from exc

    if not isinstance(document, dict):
        raise GraphError(f"{label}: not a graph (top level is not an object)")
    if "members" not in document:
        raise GraphError(f"{label}: not a graph (no 'members')")

    raw_members = document["members"]
    if isinstance(raw_members, dict):
        entries = list(raw_members.items())
    elif isinstance(raw_members, list):
        entries = [(None, member) for member in raw_members]
    else:
        raise GraphError(f"{label}: not a graph ('members' is not an object)")

    records: dict[str, dict[str, Any]] = {}
    for key, member in entries:
        if not isinstance(member, dict):
            raise GraphError(f"{label}: member {key or '?'} is not an object")
        member_type = member.get("type", TYPE_DISCRIMINATOR)
        if member_type != TYPE_DISCRIMINATOR:
            raise GraphError(f"{label}: unknown member type {member_type!r}")
        _check_member_shape(label, key, member)
        node_name = member.get("node_name") or (member.get("data") or {}).get("node_name")
        if not node_name:
            raise GraphError(f"{label}: member {key or '?'} has no node_name")
        member_id = str(member.get("member_id") or key or uuid4())
        record = dict(member)
        record["member_id"] = member_id
        record["node_name"] = str(node_name)
        records[member_id] = record
    return GraphDocument(
        members=records,
        connections=_read_connections(label, document),
    )


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _check_member_shape(label: str, key: Any, member: Mapping[str, Any]) -> None:
    """Refuse member fields that would crash population instead of loading.

    A missing field is fine (it takes its default). One that is present with
    the wrong shape would otherwise raise ``TypeError`` / ``ValueError`` /
    ``IndexError`` out of ``SamDeskMember.from_member_dict``.
    """
    who = f"{label}: member {key or member.get('member_id') or '?'}"
    position = member.get("position")
    if "position" in member and (
        not isinstance(position, (list, tuple))
        or len(position) < 2
        or not _is_number(position[0])
        or not _is_number(position[1])
    ):
        raise GraphError(f"{who} position is not a pair of numbers")
    data = member.get("data")
    if data is not None and not isinstance(data, dict):
        raise GraphError(f"{who} data is not an object")
    if isinstance(data, dict):
        for size in ("width", "height"):
            if size in data and not _is_number(data[size]):
                raise GraphError(f"{who} data.{size} is not a number")
    parameters = member.get("parameters")
    if parameters is not None and not isinstance(parameters, dict):
        raise GraphError(f"{who} parameters is not an object")


def _read_connections(label: str, document: Mapping[str, Any]) -> list[dict[str, Any]]:
    if "connections" not in document:
        return []
    raw = document["connections"]
    if not isinstance(raw, list):
        raise GraphError(f"{label}: not a graph ('connections' is not a list)")
    return [_read_connection(label, index, item) for index, item in enumerate(raw)]


def _read_connection(label: str, index: int, item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise GraphError(f"{label}: connection {index} is not an object")
    src = _read_connection_end(label, index, "src", item.get("src"))
    dst = _read_connection_end(label, index, "dst", item.get("dst"))
    kind = item.get("kind")
    if kind is None:
        raise GraphError(f"{label}: connection {index} has no kind")
    kind_text = str(kind).strip()
    # Clock cables that are no longer kinds. The live link is WHEN.
    if kind_text in {"wildcard", "poll"}:
        kind_text = "when"
    # The repo cable used to be kind git, then kind gh. The live link is REPO.
    if kind_text in {"git", "gh"}:
        kind_text = "repo"
    # The request cable used to be kind whatwhy. The live link is WORK_ORDER.
    if kind_text == "whatwhy":
        kind_text = "work_order"
    # The factory cable used to be kind where. The live link is TASK.
    if kind_text == "where":
        kind_text = "task"
    if kind_text not in PIN_KINDS:
        raise GraphError(f"{label}: connection {index} has unknown kind {kind_text!r}")
    return {"src": src, "dst": dst, "kind": kind_text}


def _read_connection_end(
    label: str, index: int, which: str, end: Any
) -> dict[str, str]:
    if not isinstance(end, dict):
        raise GraphError(f"{label}: connection {index} {which} is not an object")
    member_id = str(end.get("member_id") or "").strip()
    name = str(end.get("name") or "").strip()
    role = str(end.get("role") or "").strip()
    expected = "out" if which == "src" else "in"
    if not member_id or not name:
        raise GraphError(f"{label}: connection {index} {which} is incomplete")
    if role != expected:
        raise GraphError(
            f"{label}: connection {index} {which} role must be {expected!r}"
        )
    return {"member_id": member_id, "name": name, "role": role}


def _atomic_write_json(path: Path, payload: Any) -> None:
    """Replace ``path`` with ``payload`` as JSON.

    ``open(path, "w")`` truncates before the dump finishes, so a crash, a full
    disk, or a ``TypeError`` leaves the file empty or cut off. Write the whole
    document aside, then ``replace`` — the same pattern as ``remember_last_graph``.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def write_empty_graph(path: Any) -> Path:
    """Create ``path`` as a graph with no members. Refuses to replace a file."""
    target = Path(path)
    if target.exists():
        raise GraphError(f"{target.name}: already exists")
    try:
        _atomic_write_json(target, {"members": {}, "connections": []})
    except OSError as exc:
        raise GraphError(f"{target.name}: cannot write ({exc})") from exc
    return target


def is_graph_file(path: Any) -> bool:
    """Whether ``path`` reads as a graph. For filtering, not for reporting."""
    try:
        read_graph_document(path)
    except GraphError:
        return False
    return True


@dataclass
class PreparedGraph:
    """A graph file built into members, ready to install. Holds no board state."""

    members: dict[str, SamDeskMember]
    connections: list[dict[str, Any]]
    opaque_members: dict[str, dict[str, Any]] = field(default_factory=dict)
    opaque_connections: list[dict[str, Any]] = field(default_factory=list)
    order: list[str] = field(default_factory=list)


class GraphModel:
    """Owns the graph's members and cables, and persists them to its ``.json`` file."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else boot_graph_path()
        self.members: dict[str, SamDeskMember] = {}
        self.connections: list[dict[str, Any]] = []
        # Members the board cannot host (node not installed, or it failed to
        # import) and the cables that touch them. They are not on the board but
        # stay in the file: saving must not delete a node because it was
        # unavailable while the canvas was open.
        self.opaque_members: dict[str, dict[str, Any]] = {}
        self.opaque_connections: list[dict[str, Any]] = []
        self._member_order: list[str] = []
        # Set when this file failed to load. ``save`` then leaves it alone so
        # an empty board cannot overwrite the graph the operator still has.
        self.saves_blocked: str = ""

    # --- persistence ---

    def load(self) -> None:
        """Populate members from ``self.path``, creating an empty graph if absent."""
        if not self.path.exists():
            self.save()
            return
        self._populate(read_graph_document(self.path))

    def prepare(self, path: Any) -> "PreparedGraph":
        """Read, validate, and build ``path`` without touching the open graph.

        Raises :class:`GraphError` when the file cannot be read or a member
        cannot be built. Nothing here changes the model or the board.
        """
        candidate = Path(path)
        return self._build(read_graph_document(candidate), candidate.name)

    def load_from(self, path: Any, prepared: Optional["PreparedGraph"] = None) -> None:
        """Switch to another graph file.

        The new file is read, validated, and built **before** the current board
        is torn down, so pointing the bar at a random ``.json`` leaves the open
        graph untouched. ``prepared`` is that result from :meth:`prepare` when
        the caller already ran it.
        """
        candidate = Path(path)
        if prepared is None:
            prepared = self.prepare(candidate)
        self.close_all()
        self.path = candidate
        self.saves_blocked = ""
        self._install(prepared)

    def _populate(self, document: GraphDocument) -> None:
        self._install(self._build(document, self.path.name))

    def _build(self, document: GraphDocument, label: str) -> "PreparedGraph":
        """Turn a validated document into members and kept-aside records."""
        members: dict[str, SamDeskMember] = {}
        opaque: dict[str, dict[str, Any]] = {}
        for record in document.members.values():
            node_name = str(record.get("node_name"))
            member_id = str(record.get("member_id"))
            try:
                spec = get_fe_spec(node_name, parameters=record.get("parameters"))
            except Exception:
                log.exception("Node %r failed to load for graph %s", node_name, label)
                spec = None
            if spec is None:
                log.warning(
                    "Graph %s references node %r, which is not installed — not "
                    "hosted; its record stays in the file",
                    label,
                    node_name,
                )
                opaque[member_id] = dict(record)
                continue
            try:
                member = SamDeskMember.from_member_dict(record, spec)
            except (TypeError, ValueError, KeyError, IndexError, AttributeError) as exc:
                raise GraphError(
                    f"{label}: member {member_id} cannot be loaded ({exc})"
                ) from exc
            members[member.member_id] = member
        seated: list[dict[str, Any]] = []
        kept: list[dict[str, Any]] = []
        dropped = 0
        for conn in document.connections:
            ends = (conn["src"]["member_id"], conn["dst"]["member_id"])
            if all(end in members for end in ends):
                seated.append(dict(conn))
            elif all(end in members or end in opaque for end in ends):
                kept.append(dict(conn))
            else:
                dropped += 1
        if dropped:
            log.warning(
                "Graph %s dropped %d cable(s) whose ends are not on the board",
                label,
                dropped,
            )
        return PreparedGraph(
            members=members,
            connections=seated,
            opaque_members=opaque,
            opaque_connections=kept,
            order=list(document.members),
        )

    def _install(self, prepared: "PreparedGraph") -> None:
        self.members.clear()
        self.members.update(prepared.members)
        self.connections = prepared.connections
        self.opaque_members = prepared.opaque_members
        self.opaque_connections = prepared.opaque_connections
        self._member_order = prepared.order

    def save(self) -> None:
        if self.saves_blocked:
            log.warning("Not saving %s: %s", self.path, self.saves_blocked)
            return
        self._write()

    def _write(self) -> None:
        records: dict[str, dict[str, Any]] = {}
        # File order first, so a save does not shuffle members around.
        for member_id in self._member_order:
            if member_id in self.members:
                records[member_id] = self.members[member_id].to_member_dict()
            elif member_id in self.opaque_members:
                records[member_id] = dict(self.opaque_members[member_id])
        for member_id, member in self.members.items():
            if member_id not in records:
                records[member_id] = member.to_member_dict()
        payload = {
            "members": records,
            "connections": [dict(conn) for conn in self.connections]
            + [dict(conn) for conn in self.opaque_connections],
        }
        _atomic_write_json(self.path, payload)

    def block_saves(self, reason: str) -> None:
        """Stop writing ``self.path`` until another graph is opened or Save As."""
        self.saves_blocked = reason

    def save_as(self, path: Any) -> None:
        previous = self.path
        self.path = Path(path)
        try:
            self._write()
        except Exception:
            self.path = previous
            raise
        self.saves_blocked = ""

    def delete_file(self, path: Any = None) -> None:
        """Remove a graph file from disk (default: this graph's); the board is untouched."""
        target = Path(path) if path is not None else self.path
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise GraphError(f"{target.name}: cannot delete ({exc})") from exc

    # --- member ops ---

    def add_samdesk_node(
        self,
        name: str,
        position: tuple[float, float],
        data: Optional[dict[str, Any]] = None,
        parameters: Optional[Mapping[str, str]] = None,
        nickname: Optional[str] = None,
    ) -> SamDeskMember:
        spec = get_fe_spec(name, parameters=parameters)
        if spec is None:
            raise KeyError(f"Unknown SamDesk FE node: {name}")
        member = SamDeskMember(
            spec, position=position, data=data, parameters=parameters
        )
        member.set_nickname(nickname)
        self.members[member.member_id] = member
        self.save()
        return member

    def delete_node(self, member_id: str) -> None:
        member = self.members.get(member_id)
        if not member:
            return
        member.destroy_node()
        del self.members[member_id]
        self.connections = [
            conn
            for conn in self.connections
            if conn["src"]["member_id"] != member_id
            and conn["dst"]["member_id"] != member_id
        ]
        self.opaque_connections = [
            conn
            for conn in self.opaque_connections
            if conn["src"]["member_id"] != member_id
            and conn["dst"]["member_id"] != member_id
        ]
        self.save()

    def close_all(self) -> None:
        """Tear every hosted FE down without touching the file on disk."""
        for member in list(self.members.values()):
            member.destroy_node()
        self.members.clear()
        self.connections = []
        self.opaque_members = {}
        self.opaque_connections = []
        self._member_order = []

    def move_node(self, member_id: str, dx: float, dy: float) -> None:
        member = self.members.get(member_id)
        if not member:
            return
        member.position[0] += float(dx)
        member.position[1] += float(dy)

    # --- modules ---

    def module_document(self, member_ids: list[str]) -> dict[str, Any]:
        """Members and the cables between them, positioned from their top-left."""
        members = [self.members[mid] for mid in member_ids if mid in self.members]
        if not members:
            return {"members": {}, "connections": []}
        left = min(m.position[0] for m in members)
        top = min(m.position[1] for m in members)
        records: dict[str, dict[str, Any]] = {}
        for member in members:
            record = member.to_member_dict()
            record["position"] = [member.position[0] - left, member.position[1] - top]
            records[member.member_id] = record
        connections = [
            dict(conn)
            for conn in self.connections
            if conn["src"]["member_id"] in records and conn["dst"]["member_id"] in records
        ]
        return {"members": records, "connections": connections}

    def add_module(
        self, document: GraphDocument, origin: tuple[float, float]
    ) -> tuple[list[SamDeskMember], list[dict[str, Any]]]:
        """Add a module's members at ``origin`` under fresh ids, with their cables."""
        new_ids: dict[str, str] = {}
        added: list[SamDeskMember] = []
        for old_id, record in document.members.items():
            node_name = str(record.get("node_name"))
            parameters = record.get("parameters")
            spec = get_fe_spec(node_name, parameters=parameters)
            if spec is None:
                log.warning("Module references node %r, which is not installed — skipping", node_name)
                continue
            offset = record.get("position") or (0.0, 0.0)
            member = SamDeskMember(
                spec,
                position=(origin[0] + float(offset[0]), origin[1] + float(offset[1])),
                parameters=parameters,
                data=dict(record.get("data") or {}),
            )
            self.members[member.member_id] = member
            new_ids[old_id] = member.member_id
            added.append(member)
        cables: list[dict[str, Any]] = []
        for conn in document.connections:
            src, dst = conn["src"]["member_id"], conn["dst"]["member_id"]
            if src not in new_ids or dst not in new_ids:
                continue
            cables.append(
                {
                    "src": {**conn["src"], "member_id": new_ids[src]},
                    "dst": {**conn["dst"], "member_id": new_ids[dst]},
                    "kind": conn["kind"],
                }
            )
        self.connections.extend(cables)
        self.save()
        return added, cables

    # --- parameters ---

    def capture_parameters(self) -> dict[str, dict[str, str]]:
        """Pull current values out of every hosted FE into its member record.

        Returns the captured values per member id, for members that reported any.
        Save calls this so the write includes those live parameters.
        """
        captured: dict[str, dict[str, str]] = {}
        for member_id, member in self.members.items():
            values = member.read_live_parameters()
            if not values:
                continue
            captured[member_id] = member.set_parameters(values)
        return captured
