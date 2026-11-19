"""Old catalog ids still open: they map forward to the PascalCase node names.

``samdesk_contracts.chrome.canonical_node_name`` (``_NODE_ALIASES``) is the one
place an id from before the display-name rename is translated. Graphs saved
then name members by those ids. ``pr_manager`` is the exception: that node was
deleted, so it has no alias and a graph that names it loses the member.

No display is needed. ``GraphModel.load`` reads and resolves members without
building any widgets. The canvas fills the registry catalog at boot
(``discover_samdesk_frontends``), and a graph member saved with no parameters
resolves through that catalog, so the ``registry`` fixture fills it the same way.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from samdesk_canvas.board import samdesk_registry
from samdesk_canvas.board.graph_model import GraphModel, read_graph_document
from samdesk_contracts import discover_frontends, load_fe_spec
from samdesk_contracts.chrome import canonical_node_name, costume_for

# Legacy catalog id -> the installed node it must reach. This table is the
# contract the alias map has to keep.
LEGACY_IDS = {
    "git": "GhAccessNode",
    "git_webhook": "Webhook",
    "folder": "Folder",
    "pulse": "Pulse",
    "model": "Model",
    "vision_board": "VisionBoard",
    "cloud_factory": "CursorCloudFactory",
    "cloud_remote": "CursorRemoteFactory",
    "git_issue_builder": "IssueBuilder",
    "work_dispatcher": "IssueSelector",
    "merge_manager": "MergeResolver",
    "pull_number": "PRNumber",
    "work_stage": "TaskStage",
    "TestDispatcher": "BranchSelector",
    "switch": "Switch",
}
DELETED_IDS = ("pr_manager",)


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The canvas's boot-time catalog, restored after the test."""
    monkeypatch.setattr(samdesk_registry, "_FRONTENDS", discover_frontends())


@pytest.fixture(scope="module")
def installed() -> dict:
    catalog = discover_frontends()
    assert catalog, "discovery found no front-ends"
    return catalog


@pytest.mark.parametrize("legacy, expected", sorted(LEGACY_IDS.items()))
def test_a_legacy_id_maps_to_an_installed_node(legacy: str, expected: str, installed) -> None:
    assert canonical_node_name(legacy) == expected
    assert expected in installed, f"{legacy} maps to {expected}, which is not installed"
    # Surrounding blanks do not matter.
    assert canonical_node_name(f"  {legacy}\n") == expected


@pytest.mark.parametrize("legacy", sorted(LEGACY_IDS))
def test_a_legacy_id_resolves_to_the_same_front_end_as_its_name(legacy: str, installed) -> None:
    spec = load_fe_spec(legacy)
    assert spec is not None, legacy
    assert spec.name == LEGACY_IDS[legacy]
    assert spec.parameters == installed[spec.name].parameters
    assert costume_for(legacy) == costume_for(LEGACY_IDS[legacy])


def test_current_names_are_left_alone(installed) -> None:
    for name in installed:
        assert canonical_node_name(name) == name
    assert canonical_node_name("") == ""
    assert canonical_node_name(None) == ""  # type: ignore[arg-type]


@pytest.mark.parametrize("deleted", DELETED_IDS)
def test_a_deleted_node_id_is_not_aliased_and_is_not_installed(deleted: str, installed) -> None:
    # No alias: the id comes back unchanged, and no node answers to it.
    assert canonical_node_name(deleted) == deleted
    assert deleted not in installed
    assert deleted not in LEGACY_IDS.values()
    assert load_fe_spec(deleted) is None
    # The canvas's own lookup agrees, with or without graph parameters.
    assert samdesk_registry.get_fe_spec(deleted) is None
    assert samdesk_registry.get_fe_spec(deleted, parameters={"MAX_DEPTH": "2"}) is None


def _member(member_id: str, node_name: str, **parameters: str) -> dict:
    return {
        "member_id": member_id,
        "type": "samdesk",
        "node_name": node_name,
        "position": [10.0, 20.0],
        "parameters": dict(parameters),
        "data": {"node_name": node_name},
    }


def _end(member_id: str, name: str, role: str) -> dict:
    return {"member_id": member_id, "name": name, "role": role}


def _legacy_document() -> dict:
    members = {
        f"m-{legacy}": _member(f"m-{legacy}", legacy) for legacy in sorted(LEGACY_IDS)
    }
    members["m-git"]["parameters"] = {"GIT_URL": "https://github.com/acme/widgets"}
    members["m-work_dispatcher"]["parameters"] = {"ISSUE_LABEL": "needs-a-human"}
    members["m-pr_manager"] = _member("m-pr_manager", "pr_manager")
    return {
        "members": members,
        "connections": [
            {  # old repo cable: kind and pin both named git
                "src": _end("m-git", "git", "out"),
                "dst": _end("m-work_dispatcher", "git", "in"),
                "kind": "git",
            },
            {
                "src": _end("m-work_dispatcher", "whatwhy", "out"),
                "dst": _end("m-work_stage", "whatwhy", "in"),
                "kind": "whatwhy",
            },
            {  # the deleted node's cable is dropped with its member
                "src": _end("m-pr_manager", "gh", "out"),
                "dst": _end("m-work_dispatcher", "gh", "in"),
                "kind": "gh",
            },
        ],
    }


def test_a_graph_naming_legacy_ids_loads_and_resolves_every_member(
    tmp_path: Path, installed, registry
) -> None:
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(_legacy_document()), encoding="utf-8")

    # The file reader keeps ids as written; resolution happens when members seat.
    document = read_graph_document(path)
    assert {m["node_name"] for m in document.members.values()} == (
        set(LEGACY_IDS) | set(DELETED_IDS)
    )

    model = GraphModel(path)
    model.load()

    seated = {member_id: member.name for member_id, member in model.members.items()}
    assert seated == {f"m-{legacy}": name for legacy, name in LEGACY_IDS.items()}
    assert all(name in installed for name in seated.values())
    # The deleted node is not hosted. Its record is set aside (not dropped), so
    # a save does not erase it, and the board never sees it.
    assert "m-pr_manager" not in model.members
    assert set(model.opaque_members) == {"m-pr_manager"}
    assert model.opaque_members["m-pr_manager"]["node_name"] == "pr_manager"

    # Parameters written for the old id reach the resolved node.
    assert model.members["m-git"].parameters == {"GIT_URL": "https://github.com/acme/widgets"}
    assert model.members["m-work_dispatcher"].parameters["ISSUE_LABEL"] == "needs-a-human"

    # The cables between hosted members seat, with the repo cable rewritten
    # from kind git to kind repo. The cable to the deleted node is kept aside.
    assert sorted(conn["kind"] for conn in model.connections) == ["repo", "work_order"]
    assert all(
        conn["src"]["member_id"] in model.members and conn["dst"]["member_id"] in model.members
        for conn in model.connections
    )
    assert [conn["src"]["member_id"] for conn in model.opaque_connections] == ["m-pr_manager"]


def test_saving_a_legacy_graph_writes_the_current_names(tmp_path: Path, registry) -> None:
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(_legacy_document()), encoding="utf-8")
    model = GraphModel(path)
    model.load()

    model.save()

    saved = json.loads(path.read_text(encoding="utf-8"))
    by_id = {member_id: member["node_name"] for member_id, member in saved["members"].items()}
    # Hosted members come back under their PascalCase names...
    for legacy, name in LEGACY_IDS.items():
        assert by_id[f"m-{legacy}"] == name
    # ...and the deleted node's record is preserved exactly as it was written.
    assert by_id["m-pr_manager"] == "pr_manager"
    assert len(saved["connections"]) == 3
    assert {conn["kind"] for conn in saved["connections"]} == {"repo", "work_order"}


def test_a_graph_saved_as_test_dispatcher_loads_as_branch_selector(
    tmp_path: Path, installed, registry
) -> None:
    """The old node name seats as BranchSelector, and SKILL is not a parameter.

    Test Dispatcher sent a local skill as a work order. That parameter is
    dropped on load; MAX_DEPTH still belongs to the board.
    """
    assert canonical_node_name("TestDispatcher") == "BranchSelector"
    assert costume_for("TestDispatcher") == costume_for("BranchSelector")
    assert costume_for("TestDispatcher").title == "  BRANCH SELECTOR"

    path = tmp_path / "old-dispatcher.json"
    path.write_text(
        json.dumps(
            {
                "members": {
                    "old": _member(
                        "old",
                        "TestDispatcher",
                        SKILL="test",
                        MAX_DEPTH="6",
                        PR="1",
                    ),
                },
                "connections": [],
            }
        ),
        encoding="utf-8",
    )
    model = GraphModel(path)
    model.load()

    assert model.opaque_members == {}
    member = model.members["old"]
    assert member.name == "BranchSelector"
    assert member.name in installed
    assert "SKILL" not in member.parameters
    assert member.parameters["MAX_DEPTH"] == "6"
    assert member.parameters["PR"] == "1"
    assert "GREEN" not in member.parameters


def test_a_graph_saved_as_work_stage_loads_as_task_stage(
    tmp_path: Path, installed, registry
) -> None:
    """The previous node name and the catalog id both seat as TaskStage.

    Wave 2 adds a different node, WorkOrderStage. The old name WorkStage stays
    this alias so a graph saved before the rename still opens.
    """
    assert canonical_node_name("WorkStage") == "TaskStage"
    assert canonical_node_name("work_stage") == "TaskStage"
    assert costume_for("WorkStage") == costume_for("TaskStage")
    assert costume_for("WorkStage").title == "  TASK STAGE"

    path = tmp_path / "old-stage.json"
    path.write_text(
        json.dumps(
            {
                "members": {
                    "old-name": _member("old-name", "WorkStage"),
                    "old-id": _member("old-id", "work_stage"),
                },
                "connections": [],
            }
        ),
        encoding="utf-8",
    )
    model = GraphModel(path)
    model.load()

    assert model.opaque_members == {}
    assert set(model.members) == {"old-name", "old-id"}
    assert model.members["old-name"].name == "TaskStage"
    assert model.members["old-id"].name == "TaskStage"
    assert model.members["old-name"].name in installed


def test_a_graph_saved_as_ticket_dispatcher_loads_as_issue_selector(
    tmp_path: Path, installed, registry
) -> None:
    """The previous node name and the catalog id both seat as IssueSelector."""
    assert canonical_node_name("TicketDispatcher") == "IssueSelector"
    assert canonical_node_name("work_dispatcher") == "IssueSelector"
    assert costume_for("TicketDispatcher") == costume_for("IssueSelector")
    assert costume_for("TicketDispatcher").title == "  ISSUE SELECTOR"

    path = tmp_path / "old-selector.json"
    path.write_text(
        json.dumps(
            {
                "members": {
                    "old-name": _member("old-name", "TicketDispatcher", ISSUE_LABEL="needs-a-human"),
                    "old-id": _member("old-id", "work_dispatcher"),
                },
                "connections": [],
            }
        ),
        encoding="utf-8",
    )
    model = GraphModel(path)
    model.load()

    assert model.opaque_members == {}
    assert set(model.members) == {"old-name", "old-id"}
    assert model.members["old-name"].name == "IssueSelector"
    assert model.members["old-id"].name == "IssueSelector"
    assert model.members["old-name"].name in installed
    assert model.members["old-name"].parameters["ISSUE_LABEL"] == "needs-a-human"
