"""The graph file: read and validate it, seat legacy names, write it atomically.

A graph file is ``{"members": {member_id: {...}}, "connections": [...]}``.
Older files without ``connections`` still load (as an empty cable list), a
``members`` list is accepted, and legacy cable kinds are read as their live
kind. This is the pure part of graph loading that the canvas
(``samdesk_canvas.board.graph_model``, which builds Dear PyGui members from
it) and a graph runner (``samdesk_runtime.runner``, which builds node models
from it) share, so both accept and refuse exactly the same files. Nothing
here hosts a node; the file format is unchanged.

Pure: no Dear PyGui, no Redis.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional
from uuid import uuid4

from samdesk_contracts.runner.kinds import CABLE_KINDS, LEGACY_KINDS

# ``type`` of every member record SamDesk writes. A record without one is a
# SamDesk member too.
TYPE_DISCRIMINATOR = "samdesk"

# A saved cable end whose pin is gone seats on the pin that replaced it, when
# the node no longer declares the saved name. The canvas seats ends this way
# (``samdesk_canvas.board.cables``), and so does a runner.
LEGACY_PIN_NAMES: Mapping[str, str] = {
    "why": "work_order",
    "whatwhy": "work_order",
    "where": "task",
    "wildcard": "when",
    "poll": "when",
    "git": "repo",
    "gh": "repo",
}


class GraphError(Exception):
    """The file is not a usable graph. The message is written for an operator."""


@dataclass
class GraphDocument:
    """Validated graph file: members by id plus typed cables."""

    members: dict[str, dict[str, Any]]
    connections: list[dict[str, Any]] = field(default_factory=list)

    def payload(self) -> dict[str, Any]:
        """The document in graph-file shape (what :func:`write_graph_document` writes)."""
        return {
            "members": {mid: dict(record) for mid, record in self.members.items()},
            "connections": [dict(conn) for conn in self.connections],
        }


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
    return parse_graph_document(document, label)


def parse_graph_document(document: Any, label: str = "graph") -> GraphDocument:
    """Validate an already-decoded graph document (``label`` names it in errors)."""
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
        check_member_shape(label, key, member)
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
        connections=read_connections(label, document),
    )


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def check_member_shape(label: str, key: Any, member: Mapping[str, Any]) -> None:
    """Refuse member fields that would crash a host instead of loading.

    A missing field is fine (it takes its default). One that is present with
    the wrong shape would otherwise raise ``TypeError`` / ``ValueError`` /
    ``IndexError`` while the member is built.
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


def read_connections(label: str, document: Mapping[str, Any]) -> list[dict[str, Any]]:
    if "connections" not in document:
        return []
    raw = document["connections"]
    if not isinstance(raw, list):
        raise GraphError(f"{label}: not a graph ('connections' is not a list)")
    return [read_connection(label, index, item) for index, item in enumerate(raw)]


def read_connection(label: str, index: int, item: Any) -> dict[str, Any]:
    """One connection record; a legacy kind is read as its live kind (``LEGACY_KINDS``)."""
    if not isinstance(item, dict):
        raise GraphError(f"{label}: connection {index} is not an object")
    src = read_connection_end(label, index, "src", item.get("src"))
    dst = read_connection_end(label, index, "dst", item.get("dst"))
    kind = item.get("kind")
    if kind is None:
        raise GraphError(f"{label}: connection {index} has no kind")
    kind_text = str(kind).strip()
    # Clock cables (wildcard, poll) are WHEN; the repo cable (git, gh) is
    # REPO; the request cable (whatwhy) is WORK_ORDER; the factory cable
    # (where) is TASK.
    kind_text = LEGACY_KINDS.get(kind_text, kind_text)
    if kind_text not in CABLE_KINDS:
        raise GraphError(f"{label}: connection {index} has unknown kind {kind_text!r}")
    return {"src": src, "dst": dst, "kind": kind_text}


def read_connection_end(label: str, index: int, which: str, end: Any) -> dict[str, str]:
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


def seat_pin_name(name: str, declared: Optional[Iterable[str]]) -> str:
    """The pin a saved cable end seats on.

    ``declared`` is the names the node declares for that end's role, or
    ``None`` when nothing is known (the name is kept). A declared name is
    kept; an undeclared legacy name seats on its replacement when the node
    declares that.
    """
    if declared is None:
        return name
    names = set(declared)
    if name in names:
        return name
    seated = LEGACY_PIN_NAMES.get(name)
    if seated is not None and seated in names:
        return seated
    return name


def atomic_write_json(path: Path, payload: Any) -> None:
    """Replace ``path`` with ``payload`` as JSON.

    ``open(path, "w")`` truncates before the dump finishes, so a crash, a full
    disk, or a ``TypeError`` leaves the file empty or cut off. Write the whole
    document aside, then ``replace``.
    """
    path = Path(path)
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


def write_graph_document(path: Path, document: GraphDocument) -> None:
    """Write ``document`` to ``path`` atomically, in graph-file shape."""
    atomic_write_json(path, document.payload())
