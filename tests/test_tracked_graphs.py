"""The graphs shipped under ``graphs/`` still open, without a display.

For each tracked graph (``graphs/*.json`` and ``graphs/modules/*.json``):

- it passes the graph reader (``read_graph_document``);
- every member's ``node_name`` resolves, through ``canonical_node_name``, to an
  installed node;
- every cable has a known kind, and its two pin ends are compatible
  (``kinds_compatible``) and sit on members that are in the file;
- the file builds into a model with every member hosted and every cable kept,
  so nothing is set aside as "not installed".

The files are read, never written. The model test works on a copy.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from samdesk_canvas.board import samdesk_registry
from samdesk_canvas.board.cables import _SEAT_ON
from samdesk_canvas.board.graph_model import GraphModel, read_graph_document
from samdesk_contracts import discover_frontends
from samdesk_ui.cables import PIN_KINDS, kinds_compatible, orient_ends, pin_meta
from samdesk_contracts.chrome import canonical_node_name

ROOT = Path(__file__).resolve().parent.parent
GRAPHS = ROOT / "graphs"

# A tracked graph that genuinely fails goes here as ``{relative path: reason}``
# and runs as ``xfail(strict=True)``, so it flips to a failure the day it is fixed.
KNOWN_BROKEN: dict[str, str] = {}


def _tracked() -> list[Path]:
    # Dot folders are local and git-ignored, e.g. graphs/.mcp-backup/ (copies
    # the MCP server takes before an agent's first change).
    return sorted(
        path
        for path in GRAPHS.rglob("*.json")
        if not any(part.startswith(".") for part in path.relative_to(GRAPHS).parts)
    )


def _case(path: Path):
    label = path.relative_to(GRAPHS).as_posix()
    marks = ()
    if label in KNOWN_BROKEN:
        marks = (pytest.mark.xfail(strict=True, reason=KNOWN_BROKEN[label]),)
    return pytest.param(path, id=label, marks=marks)


TRACKED = [_case(path) for path in _tracked()]


@pytest.fixture(scope="module")
def installed() -> dict:
    catalog = discover_frontends()
    assert catalog, "discovery found no front-ends"
    return catalog


def _pin_kind(name: str, cable_kind: str) -> str:
    """Kind of the pin a saved end names.

    A saved pin called ``git``, ``gh``, ``wildcard``, ``poll``, ``why``,
    ``whatwhy``, or ``where`` seats on the pin that replaced it. A pin named for a kind has
    that kind. TASK is the one kind a node may give several pins, each with
    its own name (``upper``, ``lower``), so any other name is only allowed there.
    """
    seated = _SEAT_ON.get(name, name)
    if seated in PIN_KINDS:
        return seated
    assert cable_kind == "task", f"pin {name!r} is not a pin name, and is not a TASK cable"
    return "task"


def test_there_are_tracked_graphs() -> None:
    labels = [path.relative_to(GRAPHS).as_posix() for path in _tracked()]
    assert labels, "no tracked graphs under graphs/"
    # Saved modules live one level down and are graphs too.
    assert any(label.startswith("modules/") for label in labels), labels


@pytest.mark.parametrize("path", TRACKED)
def test_a_tracked_graph_is_a_valid_document(path: Path) -> None:
    document = read_graph_document(path)
    assert document.members, f"{path.name} has no members"
    for member_id, record in document.members.items():
        assert record["member_id"] == member_id


@pytest.mark.parametrize("path", TRACKED)
def test_every_member_names_an_installed_node(path: Path, installed) -> None:
    document = read_graph_document(path)
    missing = {
        member_id: record["node_name"]
        for member_id, record in document.members.items()
        if canonical_node_name(record["node_name"]) not in installed
    }
    assert not missing, f"{path.name} names nodes that are not installed: {missing}"


@pytest.mark.parametrize("path", TRACKED)
def test_every_member_parameter_is_declared_by_its_node(path: Path, installed) -> None:
    """A parameter the node does not declare is dropped on load, so it is stale."""
    document = read_graph_document(path)
    stale: list[str] = []
    for member_id, record in document.members.items():
        spec = installed[canonical_node_name(record["node_name"])]
        for key in record.get("parameters") or {}:
            if key not in spec.parameters:
                stale.append(f"{member_id} ({spec.name}): {key}")
    assert not stale, f"{path.name} holds parameters no node declares: {stale}"


@pytest.mark.parametrize("path", TRACKED)
def test_every_cable_joins_compatible_pins_on_members_in_the_file(path: Path) -> None:
    document = read_graph_document(path)
    problems: list[str] = []
    for index, conn in enumerate(document.connections):
        kind = conn["kind"]
        if kind not in PIN_KINDS:
            problems.append(f"cable {index}: unknown kind {kind!r}")
            continue
        ends = {}
        for which, role in (("src", "out"), ("dst", "in")):
            end = conn[which]
            record = document.members.get(end["member_id"])
            if record is None:
                problems.append(f"cable {index}: {which} member {end['member_id']} is not in the file")
                continue
            try:
                pin = _pin_kind(end["name"], kind)
            except AssertionError as exc:
                problems.append(f"cable {index}: {exc}")
                continue
            ends[which] = pin_meta(
                node=canonical_node_name(record["node_name"]),
                name=end["name"],
                role=role,
                kind=pin,
            )
        if len(ends) != 2:
            continue
        if orient_ends("src", "dst", ends["src"], ends["dst"]) is None:
            problems.append(f"cable {index}: ends are not one out and one in")
        elif not kinds_compatible(ends["src"], ends["dst"]):
            problems.append(
                f"cable {index}: {ends['src']['kind']} pin cannot reach {ends['dst']['kind']} pin"
            )
        elif ends["src"]["kind"] != kind:
            problems.append(f"cable {index}: kind {kind!r} but pins are {ends['src']['kind']!r}")
    assert not problems, f"{path.name}: " + "; ".join(problems)


@pytest.mark.parametrize("path", TRACKED)
def test_a_tracked_graph_builds_with_every_member_hosted(
    path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, installed
) -> None:
    # The canvas fills this catalog at boot. Members saved without parameters
    # resolve through it.
    monkeypatch.setattr(samdesk_registry, "_FRONTENDS", installed)
    copy = tmp_path / path.name
    shutil.copyfile(path, copy)
    document = read_graph_document(copy)

    model = GraphModel(copy)
    model.load()

    assert model.opaque_members == {}, f"{path.name}: members the canvas cannot host"
    assert set(model.members) == set(document.members)
    assert len(model.connections) == len(document.connections)
    assert model.opaque_connections == []
    for member_id, record in document.members.items():
        assert model.members[member_id].name == canonical_node_name(record["node_name"])
