"""Graph bar seams: Capture, GIT_URL from a saved graph, refuse a random JSON."""

from __future__ import annotations

import json
from pathlib import Path

import dearpygui.dearpygui as dpg
import pytest
from megadesk_contracts.testing import CanvasHarness, invoke_callback

pytestmark = pytest.mark.canvas

GIT_URL = "https://github.com/acme/widgets"


def _ticket_graph(member_id: str = "td-1") -> dict:
    return {
        "members": {
            member_id: {
                "member_id": member_id,
                "type": "megadesk",
                "nickname": "work_dispatcher",
                "node_name": "work_dispatcher",
                "position": [40.0, 40.0],
                "parameters": {"GIT_URL": GIT_URL, "ISSUE_LABEL": "needs-a-human"},
                "data": {
                    "width": 480.0,
                    "height": 160.0,
                    "node_name": "work_dispatcher",
                },
            }
        }
    }


def test_work_dispatcher_boots_from_graph_git_url_and_label(
    tmp_path: Path, artifacts_dir: Path, fast_polling: None, fake_gh
) -> None:
    path = tmp_path / "graph.json"
    path.write_text(json.dumps(_ticket_graph()), encoding="utf-8")
    with CanvasHarness(graph_path=path, artifacts_dir=artifacts_dir, supervisor_panel=False) as harness:
        driver = harness.driver_for("work_dispatcher")
        assert driver.get("git_url") == GIT_URL
        assert driver.get("label_combo") == "needs-a-human"


def test_capture_presses_live_values_into_the_graph(harness, tmp_path: Path) -> None:
    from engine.graph_bar import CAPTURE_TAG, STATUS_TAG

    driver = harness.drop("work_dispatcher")
    driver.type_into("git_url", GIT_URL)
    driver.select("label_combo", "needs-a-human")

    callback = dpg.get_item_callback(CAPTURE_TAG)
    assert callback is not None
    invoke_callback(callback, CAPTURE_TAG, None, None)

    saved = json.loads((tmp_path / "graph.json").read_text(encoding="utf-8"))
    parameters = saved["members"][driver.member_id]["parameters"]
    assert parameters["GIT_URL"] == GIT_URL
    assert parameters["ISSUE_LABEL"] == "needs-a-human"
    assert "captured" in dpg.get_value(STATUS_TAG)


def test_capture_presses_live_cables_into_the_graph(harness, tmp_path: Path) -> None:
    from engine.graph_bar import CAPTURE_TAG, STATUS_TAG
    from megadesk_contracts.cables import pin_tag

    git = harness.drop("git")
    dispatcher = harness.drop("work_dispatcher")
    src = pin_tag(git.tag_prefix, "git", "out")
    dst = pin_tag(dispatcher.tag_prefix, "git", "in")
    harness.engine.on_link("graph_editor", (src, dst))

    callback = dpg.get_item_callback(CAPTURE_TAG)
    assert callback is not None
    invoke_callback(callback, CAPTURE_TAG, None, None)

    saved = json.loads((tmp_path / "graph.json").read_text(encoding="utf-8"))
    assert saved["connections"] == [
        {
            "src": {"member_id": git.member_id, "name": "git", "role": "out"},
            "dst": {"member_id": dispatcher.member_id, "name": "git", "role": "in"},
            "kind": "git",
        }
    ]
    assert "cable" in dpg.get_value(STATUS_TAG)


def test_loading_a_graph_reseats_saved_cables(harness, tmp_path: Path, fake_gh) -> None:
    from megadesk_contracts.cables import pin_tag

    other = tmp_path / "wired.json"
    other.write_text(
        json.dumps(
            {
                "members": {
                    "git-1": {
                        "member_id": "git-1",
                        "type": "megadesk",
                        "node_name": "git",
                        "position": [40.0, 40.0],
                        "parameters": {"GIT_URL": GIT_URL},
                        "data": {"width": 280.0, "height": 120.0, "node_name": "git"},
                    },
                    "td-1": {
                        "member_id": "td-1",
                        "type": "megadesk",
                        "node_name": "work_dispatcher",
                        "position": [360.0, 40.0],
                        "parameters": {"GIT_URL": GIT_URL, "ISSUE_LABEL": "needs-a-human"},
                        "data": {
                            "width": 480.0,
                            "height": 160.0,
                            "node_name": "work_dispatcher",
                        },
                    },
                },
                "connections": [
                    {
                        "src": {
                            "member_id": "git-1",
                            "name": "git",
                            "role": "out",
                        },
                        "dst": {
                            "member_id": "td-1",
                            "name": "git",
                            "role": "in",
                        },
                        "kind": "git",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    harness.load_graph(other)

    dispatcher = harness.driver_for("work_dispatcher")
    dst = pin_tag(dispatcher.tag_prefix, "git", "in")
    assert harness.engine.cables.connected(dst)
    assert len(harness.engine.cables.links) == 1


def test_a_random_json_is_refused_and_the_board_stays(harness, tmp_path: Path) -> None:
    from engine.graph_bar import STATUS_TAG

    driver = harness.drop("work_dispatcher")
    member_id = driver.member_id
    junk = tmp_path / "package.json"
    junk.write_text('{"name": "not-a-graph"}', encoding="utf-8")

    harness.engine.graph_bar._load(junk)

    assert member_id in harness.model.members
    assert driver.is_hosted()
    assert "not a graph" in dpg.get_value(STATUS_TAG).lower()


def test_loading_another_graph_replaces_the_board(
    harness, tmp_path: Path, fake_gh
) -> None:
    dropped = harness.drop("work_dispatcher")
    other = tmp_path / "other.json"
    other.write_text(
        json.dumps(
            {
                "members": {
                    "pm-1": {
                        "member_id": "pm-1",
                        "type": "megadesk",
                        "node_name": "pr_manager",
                        "position": [40.0, 40.0],
                        "parameters": {"GIT_URL": GIT_URL},
                        "data": {
                            "width": 480.0,
                            "height": 160.0,
                            "node_name": "pr_manager",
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
    manager = harness.driver_for("pr_manager")
    assert manager.exists("issue_scroll")
    assert manager.get("git_url") == GIT_URL
