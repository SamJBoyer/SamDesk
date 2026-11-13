"""Graph-switch backend kill / force-relaunch (no live Supervisor required)."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from engine.display_engine import NODE_EDITOR, DisplayEngine
from engine.samdesk_member import hosted_node_tag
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


def _member(endpoint: str = "CursorCloudFactory", member_id: str = "m-1"):
    return SimpleNamespace(
        member_id=member_id,
        name=endpoint,
        spec=SimpleNamespace(
            name=endpoint,
            backends=(endpoint,),
            backend_parameters={},
        ),
    )


def _patch_node_selection(monkeypatch: pytest.MonkeyPatch, selected: list[str]) -> None:
    """Pretend the node editor has ``selected`` hosted-node tags selected."""
    monkeypatch.setattr(
        "engine.display_engine.dpg.does_item_exist",
        lambda tag: tag == NODE_EDITOR,
    )
    monkeypatch.setattr(
        "engine.display_engine.dpg.get_selected_links",
        lambda *_a, **_k: [],
    )
    monkeypatch.setattr(
        "engine.display_engine.dpg.get_selected_nodes",
        lambda *_a, **_k: list(selected),
    )
    monkeypatch.setattr(
        "engine.display_engine.dpg.get_item_alias",
        lambda tag: tag,
    )
    monkeypatch.setattr(
        "engine.display_engine.dpg.clear_selected_nodes",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        "engine.display_engine.destroy_hosted_node",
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
    engine = DisplayEngine(model)
    engine.cables = MagicMock()
    engine.cables.export_connections.return_value = []
    return engine, model


def test_kill_running_backends_scopes_to_outgoing_member_endpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [
            {"node_endpoint": "CursorCloudFactory", "unique_id": "cf-1"},
            {"node_endpoint": "voice_deck", "unique_id": "vd-1"},
            {"node_endpoint": "machine_factory", "unique_id": "mf-1"},
        ]
    )
    monkeypatch.setattr(
        "samdesk_contracts.SupervisorClient", lambda *a, **k: client
    )
    engine = DisplayEngine(MagicMock())

    killed = engine._kill_running_backends({"CursorCloudFactory"})

    assert killed == {"CursorCloudFactory"}
    assert client.kills == [("CursorCloudFactory", "cf-1")]


def test_maybe_launch_skips_alive_unless_force_relaunch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [{"node_endpoint": "CursorCloudFactory", "unique_id": "cf-1"}]
    )
    monkeypatch.setattr(
        "samdesk_contracts.SupervisorClient", lambda *a, **k: client
    )
    engine = DisplayEngine(MagicMock())
    member = _member()

    engine._maybe_launch_backend(member)
    assert client.launches == []

    engine._maybe_launch_backend(member, force_relaunch={"CursorCloudFactory"})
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
    engine = DisplayEngine(MagicMock())
    assert engine._kill_running_backends({"CursorCloudFactory"}) == set()


def test_force_relaunch_requests_each_endpoint_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [{"node_endpoint": "CursorCloudFactory", "unique_id": "cf-1"}]
    )
    monkeypatch.setattr(
        "samdesk_contracts.SupervisorClient", lambda *a, **k: client
    )
    engine = DisplayEngine(MagicMock())
    launched: set[str] = set()

    engine._maybe_launch_backend(
        _member("CursorCloudFactory", "a"),
        force_relaunch={"CursorCloudFactory"},
        launched=launched,
    )
    engine._maybe_launch_backend(
        _member("CursorCloudFactory", "b"),
        force_relaunch={"CursorCloudFactory"},
        launched=launched,
    )

    assert [item[0] for item in client.launches] == ["CursorCloudFactory"]
    assert client.launches[0][1]["MEMBER_ID"] == "a"


def test_delete_graph_kills_backends_when_the_board_goes_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [
            {"node_endpoint": "CursorCloudFactory", "unique_id": "cf-1"},
            {"node_endpoint": "voice_deck", "unique_id": "vd-1"},
        ]
    )
    monkeypatch.setattr(
        "samdesk_contracts.SupervisorClient", lambda *a, **k: client
    )
    monkeypatch.setattr("engine.display_engine.available_graphs", lambda: [])
    member = _member()
    model = SimpleNamespace(
        path=Path("only.json"),
        members={"m": member},
        connections=[],
        delete_file=MagicMock(),
        close_all=MagicMock(),
    )
    engine = DisplayEngine(model)
    engine.cables = MagicMock()

    engine.delete_graph()

    model.delete_file.assert_called_once()
    engine.cables.reset.assert_called_once()
    assert client.kills == [("CursorCloudFactory", "cf-1")]
    model.close_all.assert_called_once()


def test_backend_endpoints_for_reads_member_fespec_only() -> None:
    engine = DisplayEngine(MagicMock())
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
            {"node_endpoint": "CursorCloudFactory", "unique_id": "cf-1"},
            {"node_endpoint": "voice_deck", "unique_id": "vd-1"},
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


def test_delete_selected_keeps_a_backend_another_member_still_lists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [{"node_endpoint": "CursorCloudFactory", "unique_id": "cf-1"}]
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

    assert client.kills == []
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
