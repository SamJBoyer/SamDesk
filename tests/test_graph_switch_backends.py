"""Graph-switch backend kill / force-relaunch (no live Supervisor required).

The legacy local board only (``DisplayEngine(..., local_logic=True)``): since
#504 the operator board is a viewer that launches and kills no back-end; a
graph switch there sends nothing (``tests/test_canvas_viewer.py``). Wave 5
deletes these rules with the local board.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from samdesk_canvas.board.display_engine import NODE_EDITOR, DisplayEngine
from samdesk_canvas.board.graph_model import GraphError
from samdesk_canvas.board.samdesk_member import hosted_node_tag
from samdesk_contracts.pubsub import CANVAS_GRAPH, LocalPubSub, bind_pubsub


class _FakeSupervisor:
    def __init__(self, running: list[dict[str, str]]) -> None:
        self.running = list(running)
        self.kills: list[tuple[str, str]] = []
        self.launches: list[tuple[str, object]] = []
        self.redis_url = "redis://127.0.0.1:6390/0"

    def redis_ok(self) -> bool:
        return True

    def backend_ok(self) -> bool:
        return True

    def list_running(self) -> list[dict[str, str]]:
        return list(self.running)

    def kill_node(self, node_endpoint: str, unique_id: str) -> str:
        self.kills.append((node_endpoint, unique_id))
        return "kill-1"

    def launch_node(self, node_endpoint: str, parameters="") -> str:
        self.launches.append((node_endpoint, parameters))
        return "launch-1"


def _running(endpoint: str, unique_id: str, **parameters: str) -> dict[str, str]:
    """A ``list_running`` row: the parameters are what the BE was launched with."""
    return {
        "node_endpoint": endpoint,
        "unique_id": unique_id,
        "parameters": json.dumps(parameters, sort_keys=True),
    }


def _member(
    endpoint: str = "CursorCloudFactory",
    member_id: str = "m-1",
    backend_parameters: dict | None = None,
):
    return SimpleNamespace(
        member_id=member_id,
        name=endpoint,
        spec=SimpleNamespace(
            name=endpoint,
            backends=(endpoint,),
            backend_parameters=dict(backend_parameters or {}),
        ),
    )


def _patch_node_selection(monkeypatch: pytest.MonkeyPatch, selected: list[str]) -> None:
    """Pretend the node editor has ``selected`` hosted-node tags selected."""
    monkeypatch.setattr(
        "samdesk_canvas.board.display_engine.dpg.does_item_exist",
        lambda tag: tag == NODE_EDITOR,
    )
    monkeypatch.setattr(
        "samdesk_canvas.board.display_engine.dpg.get_selected_links",
        lambda *_a, **_k: [],
    )
    monkeypatch.setattr(
        "samdesk_canvas.board.display_engine.dpg.get_selected_nodes",
        lambda *_a, **_k: list(selected),
    )
    monkeypatch.setattr(
        "samdesk_canvas.board.display_engine.dpg.get_item_alias",
        lambda tag: tag,
    )
    monkeypatch.setattr(
        "samdesk_canvas.board.display_engine.dpg.clear_selected_nodes",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "samdesk_canvas.board.display_engine.destroy_hosted_node",
        lambda _tag: None,
    )


def _board(members: dict, *, path: Path = Path("game.json")):
    model = SimpleNamespace(
        path=path,
        members=dict(members),
        connections=[],
    )

    def delete_node(member_id: str) -> None:
        model.members.pop(member_id, None)

    model.delete_node = delete_node
    engine = DisplayEngine(model, local_logic=True)
    engine.cables = MagicMock()
    engine.cables.export_connections.return_value = []
    return engine, model


def test_kill_running_backends_scopes_to_the_named_members(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [
            _running("CursorCloudFactory", "cf-1", MEMBER_ID="m-1"),
            _running("CursorCloudFactory", "cf-2", MEMBER_ID="m-2"),
            _running("CursorRemoteFactory", "cr-1", MEMBER_ID="m-3"),
        ]
    )
    monkeypatch.setattr(
        "samdesk_contracts.SupervisorClient", lambda *a, **k: client
    )
    engine = DisplayEngine(MagicMock(), local_logic=True)

    killed = engine._kill_running_backends({("CursorCloudFactory", "m-1")})

    assert killed == {("CursorCloudFactory", "m-1")}
    assert client.kills == [("CursorCloudFactory", "cf-1")]


def test_a_backend_with_no_member_id_goes_only_with_its_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A BE started by hand (no MEMBER_ID) dies only when its endpoint is orphaned."""
    client = _FakeSupervisor([{"node_endpoint": "CursorCloudFactory", "unique_id": "cf-0"}])
    monkeypatch.setattr("samdesk_contracts.SupervisorClient", lambda *a, **k: client)
    engine = DisplayEngine(MagicMock(), local_logic=True)

    assert engine._kill_running_backends({("CursorCloudFactory", "m-1")}) == set()
    assert client.kills == []

    engine._kill_running_backends(set(), orphan_endpoints={"CursorCloudFactory"})
    assert client.kills == [("CursorCloudFactory", "cf-0")]


def test_maybe_launch_skips_alive_unless_force_relaunch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor([_running("CursorCloudFactory", "cf-1", MEMBER_ID="m-1")])
    monkeypatch.setattr(
        "samdesk_contracts.SupervisorClient", lambda *a, **k: client
    )
    engine = DisplayEngine(MagicMock(), local_logic=True)
    member = _member()

    engine._maybe_launch_backend(member)
    assert client.launches == []

    engine._maybe_launch_backend(member, force_relaunch={("CursorCloudFactory", "m-1")})
    assert len(client.launches) == 1
    assert client.launches[0][0] == "CursorCloudFactory"
    parameters = client.launches[0][1]
    assert parameters["MEMBER_ID"] == "m-1"


def test_kill_running_backends_logs_and_continues_when_redis_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Down:
        redis_url = "redis://127.0.0.1:6390/0"

        def redis_ok(self) -> bool:
            return False

        def backend_ok(self) -> bool:
            return True

        def list_running(self):
            raise AssertionError("must not list when Redis is down")

        def kill_node(self, *a, **k):
            raise AssertionError("must not kill when Redis is down")

    monkeypatch.setattr(
        "samdesk_contracts.SupervisorClient", lambda *a, **k: _Down()
    )
    engine = DisplayEngine(MagicMock(), local_logic=True)
    assert engine._kill_running_backends({("CursorCloudFactory", "m-1")}) == set()


def test_two_members_of_one_type_each_get_a_backend_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor([])
    monkeypatch.setattr(
        "samdesk_contracts.SupervisorClient", lambda *a, **k: client
    )
    engine = DisplayEngine(MagicMock(), local_logic=True)
    launched: set = set()

    for member_id in ("a", "b", "a"):
        engine._maybe_launch_backend(
            _member("CursorCloudFactory", member_id), launched=launched
        )

    assert [(ep, params["MEMBER_ID"]) for ep, params in client.launches] == [
        ("CursorCloudFactory", "a"),
        ("CursorCloudFactory", "b"),
    ]


def test_a_re_added_node_gets_a_backend_while_the_old_one_is_still_exiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Delete then drop again: the old BE is still listed, the new member is not."""
    client = _FakeSupervisor([_running("CursorCloudFactory", "cf-1", MEMBER_ID="m-old")])
    monkeypatch.setattr("samdesk_contracts.SupervisorClient", lambda *a, **k: client)
    engine = DisplayEngine(MagicMock(), local_logic=True)

    engine._maybe_launch_backend(_member("CursorCloudFactory", "m-new"))

    assert [(ep, params["MEMBER_ID"]) for ep, params in client.launches] == [
        ("CursorCloudFactory", "m-new")
    ]


def test_delete_graph_kills_backends_when_the_board_goes_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [
            {"node_endpoint": "CursorCloudFactory", "unique_id": "cf-1"},
            {"node_endpoint": "CursorRemoteFactory", "unique_id": "cr-1"},
        ]
    )
    monkeypatch.setattr(
        "samdesk_contracts.SupervisorClient", lambda *a, **k: client
    )
    monkeypatch.setattr("samdesk_canvas.board.display_engine.available_graphs", lambda: [])
    member = _member()
    model = SimpleNamespace(
        path=Path("only.json"),
        members={"m": member},
        connections=[],
        delete_file=MagicMock(),
        close_all=MagicMock(),
    )
    engine = DisplayEngine(model, local_logic=True)
    engine.cables = MagicMock()

    engine.delete_graph()

    model.delete_file.assert_called_once()
    engine.cables.reset.assert_called_once()
    assert client.kills == [("CursorCloudFactory", "cf-1")]
    model.close_all.assert_called_once()


def test_backend_endpoints_for_reads_member_fespec_only() -> None:
    engine = DisplayEngine(MagicMock(), local_logic=True)
    members = [
        _member("CursorCloudFactory", "a"),
        SimpleNamespace(member_id="b", spec=SimpleNamespace(backends=())),
        SimpleNamespace(member_id="c", spec=None),
    ]
    assert engine._backend_endpoints_for(members) == {"CursorCloudFactory"}


def test_delete_selected_kills_the_backend_and_records_the_graph(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Deleting the last member of an endpoint queues KILLREQUEST and CANVAS:GRAPH."""
    client = _FakeSupervisor(
        [
            _running("CursorCloudFactory", "cf-1", MEMBER_ID="m-factory"),
            _running("CursorRemoteFactory", "cr-1", MEMBER_ID="m-remote"),
        ]
    )
    monkeypatch.setattr(
        "samdesk_contracts.SupervisorClient", lambda *a, **k: client
    )
    factory = _member("CursorCloudFactory", "m-factory")
    remote = _member("CursorRemoteFactory", "m-remote")
    engine, model = _board({"m-factory": factory, "m-remote": remote})
    _patch_node_selection(monkeypatch, [hosted_node_tag("m-factory")])

    canvas_log = tmp_path / "canvas.md"
    handler = logging.FileHandler(canvas_log, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(name)s: %(message)s"))
    root = logging.getLogger()
    previous = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    heard: list[dict] = []
    bus = LocalPubSub()
    bus.subscribe(CANVAS_GRAPH, heard.append)
    bind_pubsub(bus)
    try:
        engine.delete_selected()
        bus.drain()
        handler.flush()
    finally:
        bind_pubsub(None)
        root.setLevel(previous)
        root.removeHandler(handler)
        handler.close()

    assert client.kills == [("CursorCloudFactory", "cf-1")]
    assert "m-factory" not in model.members
    assert "m-remote" in model.members
    engine.cables.forget_node.assert_called_once_with(hosted_node_tag("m-factory"))
    assert heard == [
        {
            "path": "game.json",
            "members": "1",
            "connections": "0",
        }
    ]
    text = canvas_log.read_text(encoding="utf-8")
    assert "samdesk.canvas: KILLREQUEST CursorCloudFactory unique_id=cf-1 -> kill-1" in text
    assert "samdesk.canvas: Deleted node CursorCloudFactory member_id=m-factory" in text


def test_deleting_one_of_two_kills_only_that_members_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [
            _running("CursorCloudFactory", "cf-1", MEMBER_ID="m-1"),
            _running("CursorCloudFactory", "cf-2", MEMBER_ID="m-2"),
        ]
    )
    monkeypatch.setattr(
        "samdesk_contracts.SupervisorClient", lambda *a, **k: client
    )
    engine, model = _board(
        {
            "m-1": _member("CursorCloudFactory", "m-1"),
            "m-2": _member("CursorCloudFactory", "m-2"),
        }
    )
    _patch_node_selection(monkeypatch, [hosted_node_tag("m-1")])
    heard: list[dict] = []
    bus = LocalPubSub()
    bus.subscribe(CANVAS_GRAPH, heard.append)
    bind_pubsub(bus)
    try:
        engine.delete_selected()
        bus.drain()
    finally:
        bind_pubsub(None)

    assert client.kills == [("CursorCloudFactory", "cf-1")]
    assert "m-1" not in model.members
    assert "m-2" in model.members
    assert heard[0]["members"] == "1"


def test_delete_selected_with_no_nodes_does_not_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [{"node_endpoint": "CursorCloudFactory", "unique_id": "cf-1"}]
    )
    monkeypatch.setattr(
        "samdesk_contracts.SupervisorClient", lambda *a, **k: client
    )
    engine, model = _board({"m-1": _member()})
    _patch_node_selection(monkeypatch, [])
    heard: list[dict] = []
    bus = LocalPubSub()
    bus.subscribe(CANVAS_GRAPH, heard.append)
    bind_pubsub(bus)
    try:
        engine.delete_selected()
        bus.drain()
    finally:
        bind_pubsub(None)

    assert client.kills == []
    assert "m-1" in model.members
    assert heard == []


# --- graph switch keeps the back-ends the next graph also needs ---


def _switch(
    monkeypatch: pytest.MonkeyPatch,
    client: _FakeSupervisor,
    outgoing: list,
    incoming: list,
) -> DisplayEngine:
    """Run ``load_graph`` from a board of ``outgoing`` members to one of ``incoming``."""
    monkeypatch.setattr("samdesk_contracts.SupervisorClient", lambda *a, **k: client)
    monkeypatch.setattr("samdesk_canvas.board.display_engine.remember_last_graph", lambda _p: None)
    monkeypatch.setattr("samdesk_canvas.board.display_engine.apply_theme_zoom", lambda _z: None)
    model = SimpleNamespace(
        path=Path("old.json"),
        members={m.member_id: m for m in outgoing},
        connections=[],
    )
    prepared = SimpleNamespace(members={m.member_id: m for m in incoming})

    def load_from(path, prepared=None):
        model.path = Path(path)
        model.members = dict(prepared.members)

    model.prepare = lambda _path: prepared
    model.load_from = load_from
    engine = DisplayEngine(model, local_logic=True)
    engine.cables = MagicMock()
    engine.cables.restore_connections.return_value = 0
    monkeypatch.setattr(engine, "host_member", lambda _member: None)
    monkeypatch.setattr(engine, "_sync_ref_node", lambda: None)
    engine.load_graph(Path("new.json"))
    return engine


def test_switch_keeps_a_backend_the_next_graph_launches_the_same_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor([_running("CursorCloudFactory", "cf-1", MEMBER_ID="m-1")])

    _switch(monkeypatch, client, [_member("CursorCloudFactory", "m-1")], [_member("CursorCloudFactory", "m-1")])

    assert client.kills == []
    assert client.launches == []


def test_switch_relaunches_a_backend_when_the_member_id_differs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The BE listens on ``WORK:<MEMBER_ID>``, so another member needs a new BE."""
    client = _FakeSupervisor([_running("CursorCloudFactory", "cf-1", MEMBER_ID="m-1")])

    _switch(monkeypatch, client, [_member("CursorCloudFactory", "m-1")], [_member("CursorCloudFactory", "m-2")])

    assert client.kills == [("CursorCloudFactory", "cf-1")]
    assert [(endpoint, params["MEMBER_ID"]) for endpoint, params in client.launches] == [
        ("CursorCloudFactory", "m-2")
    ]


def test_switch_relaunches_a_backend_when_its_parameters_differ(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [_running("CursorCloudFactory", "cf-1", MEMBER_ID="m-1", REPO="old")]
    )

    _switch(
        monkeypatch,
        client,
        [_member("CursorCloudFactory", "m-1", {"REPO": "old"})],
        [_member("CursorCloudFactory", "m-1", {"REPO": "new"})],
    )

    assert client.kills == [("CursorCloudFactory", "cf-1")]
    assert [params["REPO"] for _endpoint, params in client.launches] == ["new"]


def test_switch_kills_only_the_backends_the_next_graph_drops_or_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [
            _running("CursorCloudFactory", "cf-1", MEMBER_ID="m-1"),
            _running("CursorRemoteFactory", "cr-1", MEMBER_ID="m-2"),
        ]
    )

    # Cloud stays as it was; Remote is not in the next graph.
    _switch(
        monkeypatch,
        client,
        [_member("CursorCloudFactory", "m-1"), _member("CursorRemoteFactory", "m-2")],
        [_member("CursorCloudFactory", "m-1")],
    )

    assert client.kills == [("CursorRemoteFactory", "cr-1")]
    assert client.launches == []


def test_switch_launches_a_backend_only_the_next_graph_needs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor([_running("CursorCloudFactory", "cf-1", MEMBER_ID="m-1")])

    _switch(
        monkeypatch,
        client,
        [_member("CursorCloudFactory", "m-1")],
        [_member("CursorCloudFactory", "m-1"), _member("CursorRemoteFactory", "m-2")],
    )

    assert client.kills == []
    assert [endpoint for endpoint, _params in client.launches] == ["CursorRemoteFactory"]


def test_switch_with_the_supervisor_down_keeps_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Down(_FakeSupervisor):
        def backend_ok(self) -> bool:
            return False

    client = _Down([_running("CursorCloudFactory", "cf-1", MEMBER_ID="m-1")])
    engine = DisplayEngine(MagicMock(), local_logic=True)
    monkeypatch.setattr("samdesk_contracts.SupervisorClient", lambda *a, **k: client)

    key = ("CursorCloudFactory", "m-1")
    assert engine._reusable_backends({key}, {key: {"MEMBER_ID": "m-1"}}) == set()


# --- delete_graph swaps first, then deletes ---


def _real_graph(path: Path, *members: str) -> None:
    path.write_text(
        json.dumps(
            {
                "members": {
                    mid: {"type": "samdesk", "node_name": "CursorCloudFactory", "member_id": mid}
                    for mid in members
                },
                "connections": [],
            }
        ),
        encoding="utf-8",
    )


def _graph_board(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, opened: Path) -> DisplayEngine:
    import samdesk_canvas.board.graph_model as gm
    from samdesk_contracts import FeSpec

    monkeypatch.setenv("SAMDESK_GRAPHS_ROOT", str(tmp_path))
    spec = FeSpec(
        name="CursorCloudFactory",
        description="",
        icon=None,
        default_width=160,
        default_height=120,
        build=lambda *a, **k: None,
    )
    monkeypatch.setattr(gm, "get_fe_spec", lambda name, parameters=None: spec)
    monkeypatch.setattr(gm.SamDeskMember, "destroy_node", lambda self: None)
    monkeypatch.setattr("samdesk_contracts.SupervisorClient", lambda *a, **k: _FakeSupervisor([]))
    monkeypatch.setattr("samdesk_canvas.board.display_engine.apply_theme_zoom", lambda _z: None)
    model = gm.GraphModel(opened)
    model.load()
    engine = DisplayEngine(model, local_logic=True)
    engine.cables = MagicMock()
    engine.cables.restore_connections.return_value = 0
    engine.cables.export_connections.return_value = []
    monkeypatch.setattr(engine, "host_member", lambda _member: None)
    monkeypatch.setattr(engine, "_sync_ref_node", lambda: None)
    return engine


def test_delete_graph_falls_back_to_the_first_valid_graph_then_deletes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _real_graph(tmp_path / "a.json", "a-1")
    (tmp_path / "b.json").write_text("not json", encoding="utf-8")
    _real_graph(tmp_path / "c.json", "c-1")
    engine = _graph_board(monkeypatch, tmp_path, tmp_path / "a.json")

    engine.delete_graph()

    assert engine.model.path == tmp_path / "c.json"
    assert set(engine.model.members) == {"c-1"}
    assert not (tmp_path / "a.json").exists()
    assert (tmp_path / "b.json").exists()  # the broken file was skipped, not touched
    assert (tmp_path / "c.json").exists()


def test_delete_graph_keeps_the_file_when_no_fallback_can_be_opened(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _real_graph(tmp_path / "a.json", "a-1")
    _real_graph(tmp_path / "b.json", "b-1")
    engine = _graph_board(monkeypatch, tmp_path, tmp_path / "a.json")
    original = (tmp_path / "a.json").read_text(encoding="utf-8")

    def refuse(_path):
        raise GraphError("b.json: cannot be loaded")

    monkeypatch.setattr(engine.model, "prepare", refuse)

    with pytest.raises(GraphError, match="a.json not deleted"):
        engine.delete_graph()

    assert engine.model.path == tmp_path / "a.json"
    assert set(engine.model.members) == {"a-1"}
    assert (tmp_path / "a.json").read_text(encoding="utf-8") == original
