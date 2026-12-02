"""Canvas lock-in fixes: boot failure, graph files, CURRENT, and member cleanup.

Most tests are headless. The ``canvas`` ones boot a real engine.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import MagicMock

import dearpygui.dearpygui as dpg
import pytest
from samdesk_canvas.board import graph_model as gm
from samdesk_canvas.board.graph_model import (
    GraphError,
    GraphModel,
    read_graph_document,
    read_last_graph_path,
    remember_last_graph,
)
from samdesk_canvas.board.samdesk_member import destroy_hosted_node
from samdesk_contracts import FeSpec, pubsub
from samdesk_ui import frame_pump
from samdesk_ui.panel import CENTER, LEFT, Panel
from samdesk_engine import Engine


@pytest.fixture(autouse=True)
def _clean_globals():
    frame_pump.reset()
    pubsub.bind_pubsub(None)
    yield
    frame_pump.reset()
    pubsub.bind_pubsub(None)


@pytest.fixture
def graphs_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "graphs"
    home.mkdir()
    monkeypatch.setenv("SAMDESK_GRAPHS_ROOT", str(home))
    return home


def _spec(name: str = "GhAccessNode") -> FeSpec:
    return FeSpec(
        name=name,
        description="",
        icon=None,
        default_width=160,
        default_height=120,
        build=lambda *args, **kwargs: None,
    )


def _member(member_id: str = "m1", **fields) -> dict:
    record = {"type": "samdesk", "node_name": "GhAccessNode", "member_id": member_id}
    record.update(fields)
    return record


def _write(path: Path, *members: dict, connections: list | None = None) -> Path:
    path.write_text(
        json.dumps(
            {
                "members": {m["member_id"]: m for m in members},
                "connections": connections or [],
            }
        ),
        encoding="utf-8",
    )
    return path


# --- #9 shapes that validate must not crash population ---


@pytest.mark.parametrize(
    "fields, message",
    [
        ({"position": None}, "position"),
        ({"position": []}, "position"),
        ({"position": [1]}, "position"),
        ({"position": ["a", "b"]}, "position"),
        ({"position": [1, None]}, "position"),
        ({"position": "10,20"}, "position"),
        ({"position": [True, 2]}, "position"),
        ({"position": [float("nan"), 2]}, "position"),
        ({"data": [1, 2]}, "data is not an object"),
        ({"data": "abc"}, "data is not an object"),
        ({"data": {"width": "wide"}}, "data.width"),
        ({"data": {"height": None}}, "data.height"),
        ({"parameters": ["a"]}, "parameters is not an object"),
        ({"parameters": "A=1"}, "parameters is not an object"),
    ],
)
def test_a_member_field_of_the_wrong_shape_is_a_graph_error(
    tmp_path: Path, fields: dict, message: str
) -> None:
    path = _write(tmp_path / "bad.json", _member(**fields))
    with pytest.raises(GraphError, match=message):
        read_graph_document(path)


def test_a_non_object_data_with_no_node_name_is_a_graph_error_not_a_crash(
    tmp_path: Path,
) -> None:
    record = {"type": "samdesk", "member_id": "m1", "data": [1]}
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"members": {"m1": record}}), encoding="utf-8")
    with pytest.raises(GraphError, match="data is not an object"):
        read_graph_document(path)


def test_a_member_with_no_optional_fields_still_loads(tmp_path: Path) -> None:
    path = _write(tmp_path / "ok.json", _member(parameters=None, data=None))
    assert read_graph_document(path).members["m1"]["node_name"] == "GhAccessNode"


def test_a_failed_switch_leaves_the_open_graph_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A member that cannot be built must not leave a half board on the new path."""
    monkeypatch.setattr(gm, "get_fe_spec", lambda name, parameters=None: _spec(name))
    monkeypatch.setattr(gm.SamDeskMember, "destroy_node", lambda self: pytest.fail("torn down"))
    open_path = _write(tmp_path / "open.json", _member("keep", position=[1, 2]))
    model = GraphModel(open_path)
    model.load()
    target = _write(tmp_path / "target.json", _member("fine"), _member("odd"))

    real = gm.SamDeskMember.from_member_dict.__func__

    def explode(cls, record, spec):
        if record["member_id"] == "odd":
            raise ValueError("could not convert string to float")
        return real(cls, record, spec)

    monkeypatch.setattr(gm.SamDeskMember, "from_member_dict", classmethod(explode))

    with pytest.raises(GraphError, match="odd cannot be loaded"):
        model.load_from(target)

    assert model.path == open_path
    assert set(model.members) == {"keep"}


# --- #10 CURRENT is relative to the graphs home ---


def test_current_stores_a_path_relative_to_the_graphs_home(graphs_home: Path) -> None:
    graph = _write(graphs_home / "game.json", _member())
    remember_last_graph(graph)

    stored = json.loads((graphs_home / "CURRENT").read_text(encoding="utf-8"))
    assert stored == {"path": "game.json"}
    assert read_last_graph_path() == graph.resolve()


def test_current_stores_a_path_outside_the_home_as_absolute(
    graphs_home: Path, tmp_path: Path
) -> None:
    elsewhere = _write(tmp_path / "elsewhere.json", _member())
    remember_last_graph(elsewhere)

    stored = json.loads((graphs_home / "CURRENT").read_text(encoding="utf-8"))
    assert stored == {"path": str(elsewhere.resolve())}
    assert read_last_graph_path() == elsewhere.resolve()


@pytest.mark.parametrize(
    "foreign",
    # Not /workspace: the container mounts this checkout there, so that path exists.
    ["/no-such-mount/graphs/game.json", "C:\\Users\\someone\\SamDesk\\graphs\\game.json"],
)
def test_current_written_by_the_other_side_still_finds_the_file_by_name(
    graphs_home: Path, foreign: str
) -> None:
    graph = _write(graphs_home / "game.json", _member())
    (graphs_home / "CURRENT").write_text(json.dumps({"path": foreign}), encoding="utf-8")

    assert read_last_graph_path() == graph


def test_current_does_not_follow_a_relative_path_out_of_the_home(
    graphs_home: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _write(tmp_path / "secret.json", _member())
    (graphs_home / "CURRENT").write_text(
        json.dumps({"path": "../secret.json"}), encoding="utf-8"
    )
    with caplog.at_level("WARNING", logger="samdesk.canvas"):
        assert read_last_graph_path() is None
    assert "not usable" in caplog.text


def test_an_unusable_current_is_logged_before_the_fallback(
    graphs_home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (graphs_home / "CURRENT").write_text(json.dumps({"path": "gone.json"}), encoding="utf-8")
    with caplog.at_level("WARNING", logger="samdesk.canvas"):
        assert gm.boot_graph_path() == graphs_home / "default.json"
    assert "CURRENT" in caplog.text
    assert "gone.json does not exist" in caplog.text

    caplog.clear()
    (graphs_home / "CURRENT").write_text("{", encoding="utf-8")
    with caplog.at_level("WARNING", logger="samdesk.canvas"):
        assert read_last_graph_path() is None
    assert "not valid JSON" in caplog.text


def test_a_missing_current_is_not_a_warning(
    graphs_home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING", logger="samdesk.canvas"):
        assert read_last_graph_path() is None
    assert caplog.text == ""


# --- #11 save_as keeps the open path when the write fails ---


def test_save_as_that_fails_leaves_the_graph_pointing_where_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_path = _write(tmp_path / "open.json", _member())
    model = GraphModel(open_path)

    def no_space(path, payload):
        raise OSError("no space left on device")

    monkeypatch.setattr(gm, "_atomic_write_json", no_space)
    with pytest.raises(OSError, match="no space"):
        model.save_as(tmp_path / "copy.json")

    assert model.path == open_path


# --- #2 a graph that failed to load is not overwritten ---


def test_a_boot_graph_that_fails_to_load_is_not_saved_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from samdesk_canvas.main import load_boot_graph

    monkeypatch.setenv("SAMDESK_GRAPHS_ROOT", str(tmp_path / "home"))
    bad = tmp_path / "hand-edited.json"
    broken = '{"members": {"m1": {"type": "samdesk", "node_name": "GhAccessNode", "position": null}}}'
    bad.write_text(broken, encoding="utf-8")
    model = GraphModel(bad)

    with caplog.at_level("ERROR", logger="samdesk.canvas"):
        assert load_boot_graph(model, logging.getLogger("samdesk.canvas")) is False
    assert "not loaded" in caplog.text
    assert not (tmp_path / "home" / "CURRENT").exists()

    # The exit autosave and a drop onto the empty board both go through save().
    model.save()
    assert bad.read_text(encoding="utf-8") == broken

    # Another graph (or Save As) re-enables saving.
    good = _write(tmp_path / "good.json", _member())
    monkeypatch.setattr(gm, "get_fe_spec", lambda name, parameters=None: _spec(name))
    model.load_from(good)
    model.save()
    assert json.loads(good.read_text(encoding="utf-8"))["members"]["m1"]["node_name"] == "GhAccessNode"


def test_save_as_on_a_blocked_graph_writes_and_unblocks(tmp_path: Path) -> None:
    model = GraphModel(tmp_path / "bad.json")
    model.block_saves("bad")
    model.save()
    assert not (tmp_path / "bad.json").exists()

    model.save_as(tmp_path / "fresh.json")
    assert (tmp_path / "fresh.json").exists()
    model.save()
    assert (tmp_path / "fresh.json").exists()
    assert model.saves_blocked == ""


# --- #1 a failed boot does not save the half-built board ---


def test_the_canvas_panel_saves_on_shutdown_only_after_the_board_is_ready() -> None:
    from samdesk_canvas.panels.canvas import CanvasPanel

    panel = CanvasPanel(MagicMock(), save_on_shutdown=True)
    panel.board = MagicMock()

    panel.shutdown()  # boot failed before ready()
    panel.board.save_graph.assert_not_called()
    panel.board.viewer.save_now.assert_not_called()

    # The operator board views a runner: the shutdown save is a ``save``
    # design command to it, sent before the Supervisor stops the runners.
    panel.board = MagicMock()
    panel.ready()
    panel.shutdown()
    panel.board.viewer.save_now.assert_called_once()
    panel.board.save_graph.assert_not_called()

    # The legacy local board writes the file itself.
    panel.board = MagicMock()
    panel.board.viewer = None
    panel.ready()
    panel.shutdown()
    panel.board.save_graph.assert_called_once()

    panel.board = MagicMock()
    panel.shutdown()  # a second shutdown is not a booted board either
    panel.board.save_graph.assert_not_called()
    panel.board.viewer.save_now.assert_not_called()


class _FailsToBuild(Panel):
    panel_id = "boom"
    slot = LEFT
    tag = "boom_panel"
    size = 180

    def build(self, parent: str) -> None:
        raise RuntimeError("panel build failed")


@pytest.mark.canvas
def test_a_failed_boot_does_not_wipe_the_cables_from_the_graph_file(
    tmp_path: Path, graphs_home: Path
) -> None:
    from samdesk_canvas.main import setup_theme
    from samdesk_canvas.board.samdesk_registry import discover_samdesk_frontends
    from samdesk_canvas.panels.canvas import GRAPH_MENU, VIEW_MENU, CanvasPanel

    discover_samdesk_frontends()
    cable = {
        "src": {"member_id": "git-1", "name": "gh", "role": "out"},
        "dst": {"member_id": "td-1", "name": "gh", "role": "in"},
        "kind": "gh",
    }
    path = _write(
        tmp_path / "board.json",
        {"type": "samdesk", "node_name": "GhAccessNode", "member_id": "git-1", "position": [10, 10]},
        {"type": "samdesk", "node_name": "IssueSelector", "member_id": "td-1", "position": [400, 10]},
        connections=[cable],
    )
    model = GraphModel(path)
    model.load()
    seated = dict(cable)
    seated["kind"] = "repo"
    assert model.connections == [seated]
    before = path.read_text(encoding="utf-8")

    engine = Engine(
        [CanvasPanel(model, save_on_shutdown=True), _FailsToBuild()],
        width=800,
        height=600,
        viewport_pos=(0, 0),
        fill_display=False,
        frame_pace_ms=0,
        menus=(GRAPH_MENU, VIEW_MENU),
        setup_theme=setup_theme,
    )
    with pytest.raises(RuntimeError, match="panel build failed"):
        engine.boot()

    assert path.read_text(encoding="utf-8") == before
    assert json.loads(before)["connections"] == [cable]


# --- #13 a failing FE cleanup is logged, not swallowed ---


def test_destroy_hosted_node_logs_a_failing_fe_cleanup_and_still_deletes(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    tag = "samdesk::abc"
    deleted: list[str] = []

    def cleanup() -> None:
        raise RuntimeError("fe cleanup exploded")

    monkeypatch.setattr(dpg, "does_item_exist", lambda item: item in {tag, f"{tag}::content"} and tag not in deleted)
    monkeypatch.setattr(dpg, "get_item_user_data", lambda item: cleanup)
    monkeypatch.setattr(dpg, "set_item_user_data", lambda item, data: None)
    monkeypatch.setattr(dpg, "delete_item", lambda item: deleted.append(item))

    with caplog.at_level("ERROR", logger="samdesk.canvas"):
        destroy_hosted_node(tag)

    assert deleted == [tag]
    assert "FE cleanup failed for samdesk::abc" in caplog.text
    assert "fe cleanup exploded" in caplog.text
