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
crash or a failed dump leaves the previous file intact.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional
from uuid import uuid4

from samdesk_contracts.cables import PIN_KINDS

from engine.samdesk_member import TYPE_DISCRIMINATOR, SamDeskMember
from engine.samdesk_registry import get_fe_spec

log = logging.getLogger("samdesk.canvas")

# engine/ → SamDesk-Canvas/ → source/ → checkout that holds graphs/
_CANVAS_ROOT = Path(__file__).resolve().parent.parent
_SOURCE_ROOT = _CANVAS_ROOT.parent
PROJECT_ROOT = _SOURCE_ROOT.parent if _SOURCE_ROOT.name == "source" else _SOURCE_ROOT
GRAPHS_DIR = PROJECT_ROOT / "graphs"
DEFAULT_GRAPH_PATH = GRAPHS_DIR / "default.json"
GRAPH_SUFFIX = ".json"
# Pointer at the last open graph (same idea as metrics/CURRENT). Not a graph file.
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
    """Atomically record ``path`` as the graph to open on the next boot."""
    root = graphs_dir()
    root.mkdir(parents=True, exist_ok=True)
    pointer = last_graph_pointer_path()
    payload = {"path": str(Path(path).resolve())}
    tmp = root / f"{CURRENT_FILENAME}.tmp"
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(pointer)


def read_last_graph_path() -> Optional[Path]:
    """Return the last-open graph if ``Graphs/CURRENT`` still points at a usable file."""
    pointer = last_graph_pointer_path()
    if not pointer.is_file():
        return None
    try:
        text = pointer.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    raw = str(data.get("path") or "").strip()
    if not raw:
        return None
    candidate = Path(raw)
    if not candidate.is_file():
        return None
    if not is_graph_file(candidate):
        return None
    return candidate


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
    # The repo cable used to be kind git. The live link is GH.
    if kind_text == "git":
        kind_text = "gh"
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


def is_graph_file(path: Any) -> bool:
    """Whether ``path`` reads as a graph. For filtering, not for reporting."""
    try:
        read_graph_document(path)
    except GraphError:
        return False
    return True


class GraphModel:
    """Owns the graph's members and cables, and persists them to its ``.json`` file."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else boot_graph_path()
        self.members: dict[str, SamDeskMember] = {}
        self.connections: list[dict[str, Any]] = []

    # --- persistence ---

    def load(self) -> None:
        """Populate members from ``self.path``, creating an empty graph if absent."""
        if not self.path.exists():
            self.save()
            return
        self._populate(read_graph_document(self.path))

    def load_from(self, path: Any) -> None:
        """Switch to another graph file.

        The new file is read and validated **before** the current board is torn
        down, so pointing the bar at a random ``.json`` leaves the open graph
        untouched.
        """
        candidate = Path(path)
        document = read_graph_document(candidate)
        self.close_all()
        self.path = candidate
        self._populate(document)

    def _populate(self, document: GraphDocument) -> None:
        self.members.clear()
        for record in document.members.values():
            node_name = str(record.get("node_name"))
            spec = get_fe_spec(node_name, parameters=record.get("parameters"))
            if spec is None:
                log.warning(
                    "Graph %s references node %r, which is not installed — skipping",
                    self.path.name,
                    node_name,
                )
                continue
            member = SamDeskMember.from_member_dict(record, spec)
            self.members[member.member_id] = member
        # Cables to a skipped member would be written back on the next save
        # and warned about on every later load. Drop them with the member.
        seated = [
            dict(conn)
            for conn in document.connections
            if conn["src"]["member_id"] in self.members
            and conn["dst"]["member_id"] in self.members
        ]
        dropped = len(document.connections) - len(seated)
        if dropped:
            log.warning(
                "Graph %s dropped %d cable(s) whose ends are not on the board",
                self.path.name,
                dropped,
            )
        self.connections = seated

    def save(self) -> None:
        payload = {
            "members": {
                member_id: member.to_member_dict()
                for member_id, member in self.members.items()
            },
            "connections": [dict(conn) for conn in self.connections],
        }
        _atomic_write_json(self.path, payload)

    def save_as(self, path: Any) -> None:
        self.path = Path(path)
        self.save()

    def delete_file(self) -> None:
        """Remove this graph's file from disk; the board itself is untouched."""
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise GraphError(f"{self.path.name}: cannot delete ({exc})") from exc

    # --- member ops ---

    def add_samdesk_node(
        self,
        name: str,
        position: tuple[float, float],
        data: Optional[dict[str, Any]] = None,
        parameters: Optional[Mapping[str, str]] = None,
    ) -> SamDeskMember:
        spec = get_fe_spec(name, parameters=parameters)
        if spec is None:
            raise KeyError(f"Unknown SamDesk FE node: {name}")
        member = SamDeskMember(
            spec, position=position, data=data, parameters=parameters
        )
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
        self.save()

    def close_all(self) -> None:
        """Tear every hosted FE down without touching the file on disk."""
        for member in list(self.members.values()):
            member.destroy_node()
        self.members.clear()
        self.connections = []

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
        """
        captured: dict[str, dict[str, str]] = {}
        for member_id, member in self.members.items():
            values = member.read_live_parameters()
            if not values:
                continue
            captured[member_id] = member.set_parameters(values)
        return captured
