"""Graph bar (file explorer panel) seams: Save, a cabled Git URL, refuse a random JSON.

The explorer reports on the bottom status strip over local pub/sub, so a status
assertion pumps one frame first.
"""

from __future__ import annotations

import json
from pathlib import Path

import dearpygui.dearpygui as dpg
import pytest
from samdesk_canvas.testing import invoke_callback

pytestmark = pytest.mark.canvas

GIT_URL = "https://github.com/acme/widgets"


def _status(harness) -> str:
    from samdesk_canvas.panels.status import STATUS_TAG

    harness.pump(1)
    return str(dpg.get_value(STATUS_TAG) or "")


def _ticket_graph(member_id: str = "td-1") -> dict:
    return {
        "members": {
            member_id: {
                "member_id": member_id,
                "type": "samdesk",
                "nickname": "IssueSelector",
                "node_name": "IssueSelector",
                "position": [40.0, 40.0],
                "parameters": {"ISSUE_LABEL": "needs-a-human"},
                "data": {
                    "width": 480.0,
                    "height": 160.0,
                    "node_name": "IssueSelector",
                },
            },
            "git-1": {
                "member_id": "git-1",
                "type": "samdesk",
                "nickname": "git",
                "node_name": "GhAccessNode",
                "position": [40.0, 220.0],
                "parameters": {"GIT_URL": GIT_URL},
                "data": {
                    "width": 280.0,
                    "height": 72.0,
                    "node_name": "GhAccessNode",
                },
            },
        },
        "connections": [
            {
                "src": {"member_id": "git-1", "name": "git", "role": "out"},
                "dst": {"member_id": member_id, "name": "git", "role": "in"},
                "kind": "git",
            }
        ],
    }


@pytest.fixture
def harness(runner_canvas):
    return runner_canvas("graph")


def test_issue_selector_boots_label_and_repo_from_the_git_cable(runner_canvas) -> None:
    harness = runner_canvas("graph", _ticket_graph())
    driver = harness.driver_for("IssueSelector")
    assert not driver.exists("git_url")
    assert driver.get("label_combo") == "needs-a-human"
    assert harness.driver_for("GhAccessNode").get("git_url") == GIT_URL
    assert harness.board.cables.export_connections()[0]["kind"] == "repo"


def test_fenced_graphs_home_uses_stem_labels_and_dialog(harness) -> None:
    """``SAMDESK_GRAPHS_ROOT`` is the Graphs menu and the open dialog, not repo graphs/."""
    from samdesk_canvas.board.graph_model import GRAPHS_DIR, graph_choice_label, graphs_dir
    from samdesk_canvas.panels.file_explorer import GRAPH_LIST_MENU

    home = graphs_dir()
    assert home != GRAPHS_DIR
    assert home.is_dir()
    inside = home / "studio.json"
    inside.write_text(json.dumps({"members": {}}), encoding="utf-8")
    outside = harness.board.graph_path()
    explorer = harness.engine.panel("files")

    explorer.refresh()

    items = [
        str(dpg.get_item_label(child) or "")
        for child in dpg.get_item_children(GRAPH_LIST_MENU, slot=1) or []
    ]
    assert "studio" in items
    assert str(inside) not in items
    assert graph_choice_label(outside) in items
    assert explorer._dialog_default_path() == str(home)


def test_save_presses_live_values_into_the_graph(harness, tmp_path: Path) -> None:
    from samdesk_canvas.panels.file_explorer import SAVE_TAG

    driver = harness.drop("IssueSelector")
    driver.select("label_combo", "needs-a-human")
    harness.settle()

    callback = dpg.get_item_callback(SAVE_TAG)
    assert callback is not None
    invoke_callback(callback, SAVE_TAG, None, None)

    harness.settle()
    saved = json.loads((harness.model.path).read_text(encoding="utf-8"))
    parameters = saved["members"][driver.member_id]["parameters"]
    assert "GIT_URL" not in parameters
    assert parameters["ISSUE_LABEL"] == "needs-a-human"
    assert "saved" in _status(harness)


def test_save_as_presses_live_values_into_the_new_graph(harness, tmp_path: Path) -> None:
    from samdesk_canvas.panels.file_explorer import NAME_TAG, SAVE_AS_OK, SAVE_AS_TAG

    driver = harness.drop("IssueSelector")
    driver.select("label_combo", "needs-a-human")
    harness.settle()

    opener = dpg.get_item_callback(SAVE_AS_TAG)
    assert opener is not None
    invoke_callback(opener, SAVE_AS_TAG, None, None)
    dpg.set_value(NAME_TAG, "renamed")

    callback = dpg.get_item_callback(SAVE_AS_OK)
    assert callback is not None
    invoke_callback(callback, SAVE_AS_OK, None, None)

    harness.wait_until(lambda: (tmp_path / "graphs" / "renamed.json").exists())
    saved = json.loads((tmp_path / "graphs" / "renamed.json").read_text(encoding="utf-8"))
    parameters = saved["members"][driver.member_id]["parameters"]
    assert parameters["ISSUE_LABEL"] == "needs-a-human"


def test_ctrl_s_saves_live_parameters(
    harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = harness.drop("IssueSelector")
    driver.select("label_combo", "needs-a-human")
    harness.settle()
    path = harness.model.path

    monkeypatch.setattr(dpg, "is_key_down", lambda key: False)
    harness.engine._on_key(None, dpg.mvKey_S)
    before = json.loads(path.read_text(encoding="utf-8"))
    assert before["members"][driver.member_id]["parameters"].get("ISSUE_LABEL") != "needs-a-human"

    monkeypatch.setattr(dpg, "is_key_down", lambda key: key == dpg.mvKey_LControl)
    harness.engine._on_key(None, dpg.mvKey_S)

    harness.settle()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["members"][driver.member_id]["parameters"]["ISSUE_LABEL"] == "needs-a-human"
    assert "saved" in _status(harness)


def test_save_presses_live_cables_into_the_graph(harness, tmp_path: Path) -> None:
    from samdesk_ui.cables import pin_tag
    from samdesk_canvas.panels.file_explorer import SAVE_TAG

    dispatcher = harness.drop("IssueSelector")
    stage = harness.drop("TaskStage")
    src = pin_tag(dispatcher.tag_prefix, "work_order", "out")
    dst = pin_tag(stage.tag_prefix, "work_order", "in")
    harness.board.on_link("graph_editor", (src, dst))
    harness.wait_until(lambda: len(harness.board.cables.links) == 1)

    callback = dpg.get_item_callback(SAVE_TAG)
    assert callback is not None
    invoke_callback(callback, SAVE_TAG, None, None)

    harness.settle()
    saved = json.loads((harness.model.path).read_text(encoding="utf-8"))
    assert saved["connections"] == [
        {
            "src": {"member_id": dispatcher.member_id, "name": "work_order", "role": "out"},
            "dst": {"member_id": stage.member_id, "name": "work_order", "role": "in"},
            "kind": "work_order",
        }
    ]
    assert "saved" in _status(harness)


def test_loading_a_graph_reseats_saved_cables(harness, tmp_path: Path, fake_gh) -> None:
    from samdesk_ui.cables import pin_tag

    other = harness.model.path.parent / "wired.json"
    other.write_text(
        json.dumps(
            {
                "members": {
                    "td-1": {
                        "member_id": "td-1",
                        "type": "samdesk",
                        "node_name": "IssueSelector",
                        "position": [40.0, 40.0],
                        "parameters": {"ISSUE_LABEL": "needs-a-human"},
                        "data": {
                            "width": 480.0,
                            "height": 160.0,
                            "node_name": "IssueSelector",
                        },
                    },
                    "cf-1": {
                        "member_id": "cf-1",
                        "type": "samdesk",
                        "node_name": "TaskStage",
                        "position": [360.0, 40.0],
                        "parameters": {},
                        "data": {
                            "width": 440.0,
                            "height": 140.0,
                            "node_name": "TaskStage",
                        },
                    },
                },
                "connections": [
                    {
                        "src": {
                            "member_id": "td-1",
                            "name": "whatwhy",
                            "role": "out",
                        },
                        "dst": {
                            "member_id": "cf-1",
                            "name": "whatwhy",
                            "role": "in",
                        },
                        "kind": "whatwhy",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    harness.load_graph(other)

    factory = harness.driver_for("TaskStage")
    dst = pin_tag(factory.tag_prefix, "work_order", "in")
    assert harness.board.cables.connected(dst)
    assert len(harness.board.cables.links) == 1
    saved = harness.board.cables.export_connections()
    assert saved[0]["kind"] == "work_order"
    assert saved[0]["src"]["name"] == "work_order"
    assert saved[0]["dst"]["name"] == "work_order"


def test_loading_a_graph_seats_a_saved_why_cable_on_work_order(
    harness, tmp_path: Path, fake_gh
) -> None:
    """Graphs saved before the pins merged still connect."""
    from samdesk_ui.cables import pin_tag

    other = harness.model.path.parent / "legacy-why.json"
    other.write_text(
        json.dumps(
            {
                "members": {
                    "td-1": {
                        "member_id": "td-1",
                        "type": "samdesk",
                        "node_name": "IssueSelector",
                        "position": [40.0, 40.0],
                        "parameters": {},
                        "data": {
                            "width": 480.0,
                            "height": 160.0,
                            "node_name": "IssueSelector",
                        },
                    },
                    "cf-1": {
                        "member_id": "cf-1",
                        "type": "samdesk",
                        "node_name": "TaskStage",
                        "position": [360.0, 40.0],
                        "parameters": {},
                        "data": {
                            "width": 440.0,
                            "height": 140.0,
                            "node_name": "TaskStage",
                        },
                    },
                },
                "connections": [
                    {
                        "src": {"member_id": "td-1", "name": "why", "role": "out"},
                        "dst": {"member_id": "cf-1", "name": "why", "role": "in"},
                        "kind": "why",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    harness.load_graph(other)

    stage = harness.driver_for("TaskStage")
    assert harness.board.cables.connected(pin_tag(stage.tag_prefix, "work_order", "in"))
    assert len(harness.board.cables.links) == 1


def test_loading_a_graph_seats_saved_whatwhy_and_where_on_work_order_and_task(
    harness, tmp_path: Path, fake_gh
) -> None:
    """A cable saved as whatwhy or where seats on work_order or task."""
    from samdesk_ui.cables import pin_tag

    other = harness.model.path.parent / "legacy-cables.json"
    other.write_text(
        json.dumps(
            {
                "members": {
                    "td-1": {
                        "member_id": "td-1",
                        "type": "samdesk",
                        "node_name": "IssueSelector",
                        "position": [40.0, 40.0],
                        "parameters": {},
                        "data": {"node_name": "IssueSelector"},
                    },
                    "stage-1": {
                        "member_id": "stage-1",
                        "type": "samdesk",
                        "node_name": "TaskStage",
                        "position": [360.0, 40.0],
                        "parameters": {},
                        "data": {"node_name": "TaskStage"},
                    },
                    "factory-1": {
                        "member_id": "factory-1",
                        "type": "samdesk",
                        "node_name": "CursorCloudFactory",
                        "position": [680.0, 40.0],
                        "parameters": {},
                        "data": {"node_name": "CursorCloudFactory"},
                    },
                },
                "connections": [
                    {
                        "src": {"member_id": "td-1", "name": "whatwhy", "role": "out"},
                        "dst": {"member_id": "stage-1", "name": "whatwhy", "role": "in"},
                        "kind": "whatwhy",
                    },
                    {
                        "src": {"member_id": "stage-1", "name": "where", "role": "out"},
                        "dst": {"member_id": "factory-1", "name": "where", "role": "in"},
                        "kind": "where",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    harness.load_graph(other)

    dispatcher = harness.driver_for("IssueSelector")
    stage = harness.driver_for("TaskStage")
    factory = harness.driver_for("CursorCloudFactory")
    assert harness.board.cables.connected(pin_tag(stage.tag_prefix, "work_order", "in"))
    assert harness.board.cables.connected(pin_tag(factory.tag_prefix, "task", "in"))
    saved = harness.board.cables.export_connections()
    assert {rec["kind"] for rec in saved} == {"work_order", "task"}
    assert {rec["src"]["name"] for rec in saved} == {"work_order", "task"}
    assert {rec["dst"]["name"] for rec in saved} == {"work_order", "task"}
    work_order = next(rec for rec in saved if rec["kind"] == "work_order")
    task = next(rec for rec in saved if rec["kind"] == "task")
    assert work_order["src"]["member_id"] == dispatcher.member_id
    assert work_order["dst"]["member_id"] == stage.member_id
    assert task["src"]["member_id"] == stage.member_id
    assert task["dst"]["member_id"] == factory.member_id


def test_loading_a_graph_seats_a_saved_clock_cable_on_when(
    harness, tmp_path: Path, fake_gh
) -> None:
    """A wildcard output and a poll clock pin seat on when. The link kind is when."""
    from samdesk_ui.cables import pin_tag

    other = harness.model.path.parent / "legacy-clock.json"
    other.write_text(
        json.dumps(
            {
                "members": {
                    "pulse-1": {
                        "member_id": "pulse-1",
                        "type": "samdesk",
                        "node_name": "Pulse",
                        "position": [40.0, 40.0],
                        "parameters": {},
                        "data": {"node_name": "Pulse"},
                    },
                    "board-1": {
                        "member_id": "board-1",
                        "type": "samdesk",
                        "node_name": "IssueSelector",
                        "position": [280.0, 40.0],
                        "parameters": {},
                        "data": {"node_name": "IssueSelector"},
                    },
                    "stage-1": {
                        "member_id": "stage-1",
                        "type": "samdesk",
                        "node_name": "TaskStage",
                        "position": [520.0, 40.0],
                        "parameters": {},
                        "data": {"node_name": "TaskStage"},
                    },
                },
                "connections": [
                    {
                        "src": {"member_id": "pulse-1", "name": "wildcard", "role": "out"},
                        "dst": {"member_id": "board-1", "name": "poll", "role": "in"},
                        "kind": "wildcard",
                    },
                    {
                        "src": {"member_id": "pulse-1", "name": "wildcard", "role": "out"},
                        "dst": {"member_id": "stage-1", "name": "wildcard", "role": "in"},
                        "kind": "wildcard",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    harness.load_graph(other)

    pulse = harness.driver_for("Pulse")
    board = harness.driver_for("IssueSelector")
    stage = harness.driver_for("TaskStage")
    assert harness.board.cables.connected(pin_tag(board.tag_prefix, "when", "in"))
    assert harness.board.cables.connected(pin_tag(stage.tag_prefix, "when", "in"))
    assert not harness.board.cables.connected(pin_tag(board.tag_prefix, "poll", "in"))
    src = pin_tag(pulse.tag_prefix, "when", "out")
    kinds = {link.kind for link in harness.board.cables.links.values() if link.src == src}
    assert kinds == {"when"}
    saved = harness.board.cables.export_connections()
    assert {rec["kind"] for rec in saved} == {"when"}
    assert {rec["src"]["name"] for rec in saved} == {"when"}
    assert {rec["dst"]["name"] for rec in saved} == {"when"}


def test_loading_a_graph_deletes_old_cable_widgets_and_themes(
    harness, tmp_path: Path, fake_gh
) -> None:
    """Graph switch must dpg-delete link widgets and their standalone themes."""
    from samdesk_ui.cables import pin_tag

    dispatcher = harness.drop("IssueSelector")
    factory = harness.drop("TaskStage")
    src = pin_tag(dispatcher.tag_prefix, "work_order", "out")
    dst = pin_tag(factory.tag_prefix, "work_order", "in")
    harness.board.on_link("graph_editor", (src, dst))
    harness.wait_until(lambda: len(harness.board.cables.links) == 1)
    assert len(harness.board.cables.links) == 1

    old_link = next(iter(harness.board.cables.links.values()))
    old_item = old_link.item
    old_theme = old_link.theme
    assert dpg.does_item_exist(old_item)
    assert dpg.does_item_exist(old_theme)

    other = harness.model.path.parent / "empty-board.json"
    other.write_text(json.dumps({"members": {}}), encoding="utf-8")
    harness.load_graph(other)

    assert not dpg.does_item_exist(old_item)
    assert not dpg.does_item_exist(old_theme)
    assert harness.board.cables.links == {}


def test_a_random_json_is_refused_and_the_board_stays(harness, tmp_path: Path) -> None:
    from samdesk_ui.cables import pin_tag

    dispatcher = harness.drop("IssueSelector")
    factory = harness.drop("TaskStage")
    member_id = dispatcher.member_id
    src = pin_tag(dispatcher.tag_prefix, "work_order", "out")
    dst = pin_tag(factory.tag_prefix, "work_order", "in")
    harness.board.on_link("graph_editor", (src, dst))
    harness.wait_until(lambda: len(harness.board.cables.links) == 1)
    assert len(harness.board.cables.links) == 1

    junk = harness.model.path.parent / "package.json"
    junk.write_text('{"name": "not-a-graph"}', encoding="utf-8")

    harness.engine.panel("files")._load(junk)

    assert member_id in harness.model.members
    assert dispatcher.is_hosted()
    assert len(harness.board.cables.links) == 1
    assert "not a graph" in _status(harness).lower()


def test_loading_another_graph_replaces_the_board(
    harness, tmp_path: Path, fake_gh
) -> None:
    dropped = harness.drop("IssueSelector")
    other = harness.model.path.parent / "other.json"
    other.write_text(
        json.dumps(
            {
                "members": {
                    "pm-1": {
                        "member_id": "pm-1",
                        "type": "samdesk",
                        "node_name": "MergeResolver",
                        "position": [40.0, 40.0],
                        # MergeResolver's only declared parameter is MAX_DEPTH.
                        "parameters": {"MAX_DEPTH": "3"},
                        "data": {
                            "width": 480.0,
                            "height": 160.0,
                            "node_name": "MergeResolver",
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    harness.load_graph(other)

    assert dropped.member_id not in harness.model.members
    assert not dropped.is_hosted()
    manager = harness.driver_for("MergeResolver")
    assert manager.exists("issue_scroll")
    # The saved parameter reached the rebuilt node, so the load rebuilt it from
    # the file and did not reuse the catalog spec.
    assert manager.get("max_depth") == 3
    assert not manager.exists("git_url")
    assert harness.model.members["pm-1"].name == "MergeResolver"
