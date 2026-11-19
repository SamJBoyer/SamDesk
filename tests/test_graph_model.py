"""Graph files are validated before they replace the open board."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from samdesk_canvas.board.graph_model import (
    GraphError,
    GraphModel,
    boot_graph_path,
    graph_choice_label,
    read_graph_document,
    read_last_graph_path,
    remember_last_graph,
)
from samdesk_contracts import FeSpec


def test_read_graph_document_rejects_a_random_json(tmp_path: Path) -> None:
    path = tmp_path / "package.json"
    path.write_text('{"name": "not-a-graph", "version": "1.0"}', encoding="utf-8")
    with pytest.raises(GraphError, match="no 'members'"):
        read_graph_document(path)


def test_read_graph_document_rejects_invalid_json(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(GraphError, match="not valid JSON"):
        read_graph_document(path)


def test_read_graph_document_rejects_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(GraphError, match="no such file"):
        read_graph_document(tmp_path / "gone.json")


def test_read_graph_document_rejects_an_unknown_member_type(tmp_path: Path) -> None:
    path = tmp_path / "graph.json"
    path.write_text(
        json.dumps({"members": {"m1": {"type": "unknown", "node_name": "x"}}}),
        encoding="utf-8",
    )
    with pytest.raises(GraphError, match="unknown member type"):
        read_graph_document(path)


def test_read_graph_document_accepts_parameters(tmp_path: Path) -> None:
    path = tmp_path / "graph.json"
    path.write_text(
        json.dumps(
            {
                "members": {
                    "m1": {
                        "type": "samdesk",
                        "node_name": "TicketDispatcher",
                        "position": [1, 2],
                        "parameters": {"GIT_URL": "https://github.com/acme/widgets"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    records = read_graph_document(path)
    assert records.members["m1"]["node_name"] == "TicketDispatcher"
    assert records.members["m1"]["parameters"]["GIT_URL"] == "https://github.com/acme/widgets"
    assert records.members["m1"]["member_id"] == "m1"
    assert records.connections == []


def test_remember_last_graph_round_trips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import samdesk_canvas.board.graph_model as gm

    monkeypatch.setattr(gm, "GRAPHS_DIR", tmp_path)
    monkeypatch.setattr(gm, "DEFAULT_GRAPH_PATH", tmp_path / "default.json")
    graph = tmp_path / "core.json"
    graph.write_text(json.dumps({"members": {}}), encoding="utf-8")

    remember_last_graph(graph)
    assert read_last_graph_path() == graph.resolve()
    assert boot_graph_path() == graph.resolve()


def test_graph_choice_label_follows_the_fenced_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Combo labels use the graphs home, not the ``GRAPHS_DIR`` constant."""
    import samdesk_canvas.board.graph_model as gm

    home = tmp_path / "fence"
    home.mkdir()
    inside = home / "studio.json"
    inside.write_text("{}", encoding="utf-8")
    outside = tmp_path / "elsewhere.json"
    outside.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("SAMDESK_GRAPHS_ROOT", str(home))

    assert gm.graphs_dir() != gm.GRAPHS_DIR
    assert graph_choice_label(inside) == "studio"
    assert graph_choice_label(inside.resolve()) == "studio"
    assert graph_choice_label(outside) == str(outside)
    assert graph_choice_label(home / "later.json") == "later"


def test_samdesk_graphs_root_overrides_module_constant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``SAMDESK_GRAPHS_ROOT`` wins at call time over the ``GRAPHS_DIR`` constant."""
    import samdesk_canvas.board.graph_model as gm

    isolated = tmp_path / "isolated"
    isolated.mkdir()
    monkeypatch.setenv("SAMDESK_GRAPHS_ROOT", str(isolated))
    # Leave GRAPHS_DIR at the repo path; the env must still win.
    graph = isolated / "core.json"
    graph.write_text(json.dumps({"members": {}}), encoding="utf-8")

    remember_last_graph(graph)
    assert gm.last_graph_pointer_path() == isolated / "CURRENT"
    assert read_last_graph_path() == graph.resolve()
    assert (isolated / "CURRENT").is_file()
    assert gm.graphs_dir() == isolated
    assert gm.graphs_dir() != gm.GRAPHS_DIR


def test_boot_graph_path_falls_back_when_pointer_is_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import samdesk_canvas.board.graph_model as gm

    default = tmp_path / "default.json"
    monkeypatch.setattr(gm, "GRAPHS_DIR", tmp_path)
    monkeypatch.setattr(gm, "DEFAULT_GRAPH_PATH", default)
    (tmp_path / "CURRENT").write_text(
        json.dumps({"path": str(tmp_path / "gone.json")}),
        encoding="utf-8",
    )
    assert boot_graph_path() == default


def test_boot_graph_path_ignores_a_non_graph_pointer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import samdesk_canvas.board.graph_model as gm

    default = tmp_path / "default.json"
    junk = tmp_path / "package.json"
    junk.write_text('{"name": "not-a-graph"}', encoding="utf-8")
    monkeypatch.setattr(gm, "GRAPHS_DIR", tmp_path)
    monkeypatch.setattr(gm, "DEFAULT_GRAPH_PATH", default)
    remember_last_graph(junk)
    assert read_last_graph_path() is None
    assert boot_graph_path() == default


def test_read_graph_document_accepts_connections(tmp_path: Path) -> None:
    path = tmp_path / "graph.json"
    path.write_text(
        json.dumps(
            {
                "members": {
                    "git-1": {
                        "type": "samdesk",
                        "node_name": "GhAccessNode",
                    },
                    "td-1": {
                        "type": "samdesk",
                        "node_name": "TicketDispatcher",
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
    document = read_graph_document(path)
    assert document.connections == [
        {
            "src": {"member_id": "git-1", "name": "git", "role": "out"},
            "dst": {"member_id": "td-1", "name": "git", "role": "in"},
            "kind": "repo",
        }
    ]


def test_read_graph_document_reads_a_clock_cable_as_when(tmp_path: Path) -> None:
    path = tmp_path / "graph.json"
    path.write_text(
        json.dumps(
            {
                "members": {
                    "pulse-1": {"type": "samdesk", "node_name": "Pulse"},
                    "board-1": {"type": "samdesk", "node_name": "TicketDispatcher"},
                },
                "connections": [
                    {
                        "src": {
                            "member_id": "pulse-1",
                            "name": "wildcard",
                            "role": "out",
                        },
                        "dst": {
                            "member_id": "board-1",
                            "name": "poll",
                            "role": "in",
                        },
                        "kind": "wildcard",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    document = read_graph_document(path)
    assert document.connections == [
        {
            "src": {"member_id": "pulse-1", "name": "wildcard", "role": "out"},
            "dst": {"member_id": "board-1", "name": "poll", "role": "in"},
            "kind": "when",
        }
    ]


def test_read_graph_document_rejects_a_bad_connection(tmp_path: Path) -> None:
    path = tmp_path / "graph.json"
    path.write_text(
        json.dumps(
            {
                "members": {
                    "m1": {"type": "samdesk", "node_name": "GhAccessNode"},
                },
                "connections": [{"src": "git-1", "dst": "td-1", "kind": "git"}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(GraphError, match="src is not an object"):
        read_graph_document(path)


class _StubMember:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def to_member_dict(self) -> dict:
        return dict(self._payload)


def test_save_leaves_the_previous_graph_when_a_value_will_not_serialize(
    tmp_path: Path,
) -> None:
    path = tmp_path / "board.json"
    original = '{"members": {"old": true}}'
    path.write_text(original, encoding="utf-8")
    model = GraphModel(path)
    model.members["m"] = _StubMember({"bad": object()})  # type: ignore[assignment]

    with pytest.raises(TypeError):
        model.save()

    assert path.read_text(encoding="utf-8") == original
    assert not (tmp_path / "board.json.tmp").exists()


def test_save_leaves_the_previous_graph_when_the_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "board.json"
    original = '{"members": {"old": true}}'
    path.write_text(original, encoding="utf-8")
    model = GraphModel(path)
    model.members["m"] = _StubMember(  # type: ignore[assignment]
        {"member_id": "m", "type": "samdesk", "node_name": "GhAccessNode"}
    )
    real_write = Path.write_text

    def fail_mid_write(self: Path, data: str, *args, **kwargs):
        if self.name.endswith(".tmp"):
            real_write(self, "{", encoding="utf-8")
            raise OSError("no space left on device")
        return real_write(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_mid_write)
    with pytest.raises(OSError, match="no space"):
        model.save()

    assert path.read_text(encoding="utf-8") == original
    assert not (tmp_path / "board.json.tmp").exists()


def test_save_replaces_the_graph_and_removes_the_temp_file(tmp_path: Path) -> None:
    path = tmp_path / "board.json"
    path.write_text('{"members": {"old": true}}', encoding="utf-8")
    model = GraphModel(path)
    model.members["m"] = _StubMember(  # type: ignore[assignment]
        {"member_id": "m", "type": "samdesk", "node_name": "GhAccessNode"}
    )
    model.save()

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["members"]["m"]["node_name"] == "GhAccessNode"
    assert saved["connections"] == []
    assert not (tmp_path / "board.json.tmp").exists()


def _git_spec() -> FeSpec:
    return FeSpec(
        name="GhAccessNode",
        description="",
        icon=None,
        default_width=160,
        default_height=120,
        build=lambda *args, **kwargs: None,
    )


def test_load_keeps_a_member_it_cannot_host_and_its_cables_in_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """An uninstalled node is not hosted, but opening and saving must not delete it."""
    import samdesk_canvas.board.graph_model as gm

    def only_git(name: str, parameters=None):
        return _git_spec() if name == "GhAccessNode" else None

    monkeypatch.setattr(gm, "get_fe_spec", only_git)
    seated = {
        "src": {"member_id": "keep", "name": "git", "role": "out"},
        "dst": {"member_id": "also", "name": "git", "role": "in"},
        "kind": "git",
    }
    touches_gone = {
        "src": {"member_id": "keep", "name": "git", "role": "out"},
        "dst": {"member_id": "gone", "name": "git", "role": "in"},
        "kind": "git",
    }
    dangling = {
        "src": {"member_id": "keep", "name": "git", "role": "out"},
        "dst": {"member_id": "nobody", "name": "git", "role": "in"},
        "kind": "git",
    }
    gone_record = {
        "type": "samdesk",
        "node_name": "missing",
        "member_id": "gone",
        "position": [20, 0],
        "parameters": {"X": "1"},
        "data": {"width": 300, "height": 200, "node_name": "missing", "extra": [1]},
    }
    path = tmp_path / "board.json"
    path.write_text(
        json.dumps(
            {
                "members": {
                    "keep": {
                        "type": "samdesk",
                        "node_name": "GhAccessNode",
                        "member_id": "keep",
                        "position": [0, 0],
                    },
                    "gone": gone_record,
                    "also": {
                        "type": "samdesk",
                        "node_name": "GhAccessNode",
                        "member_id": "also",
                        "position": [10, 0],
                    },
                },
                "connections": [seated, touches_gone, dangling],
            }
        ),
        encoding="utf-8",
    )
    model = GraphModel(path)
    with caplog.at_level("WARNING"):
        model.load()

    # Not hosted, and the board's cables are only the seated ones.
    assert set(model.members) == {"keep", "also"}
    loaded = dict(seated)
    loaded["kind"] = "repo"
    assert model.connections == [loaded]
    assert "not installed" in caplog.text
    assert "dropped 1 cable" in caplog.text  # only the one with no member at all

    model.save()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert list(saved["members"]) == ["keep", "gone", "also"]
    assert saved["members"]["gone"] == gone_record
    gone_cable = dict(touches_gone)
    gone_cable["kind"] = "repo"
    assert saved["connections"] == [loaded, gone_cable]


def test_deleting_a_member_drops_the_kept_cables_that_touch_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import samdesk_canvas.board.graph_model as gm

    monkeypatch.setattr(
        gm, "get_fe_spec", lambda name, parameters=None: _git_spec() if name == "GhAccessNode" else None
    )
    path = tmp_path / "board.json"
    path.write_text(
        json.dumps(
            {
                "members": {
                    "keep": {"type": "samdesk", "node_name": "GhAccessNode"},
                    "gone": {"type": "samdesk", "node_name": "missing"},
                },
                "connections": [
                    {
                        "src": {"member_id": "keep", "name": "gh", "role": "out"},
                        "dst": {"member_id": "gone", "name": "gh", "role": "in"},
                        "kind": "gh",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(gm.SamDeskMember, "destroy_node", lambda self: None)
    model = GraphModel(path)
    model.load()
    model.delete_node("keep")

    saved = json.loads(path.read_text(encoding="utf-8"))
    assert list(saved["members"]) == ["gone"]
    assert saved["connections"] == []
