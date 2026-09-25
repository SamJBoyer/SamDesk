"""Graph-switch backend kill / force-relaunch (no live Supervisor required)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from engine.display_engine import DisplayEngine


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


def _member(endpoint: str = "cloud_factory", member_id: str = "m-1"):
    return SimpleNamespace(
        member_id=member_id,
        spec=SimpleNamespace(
            name=endpoint,
            backends=(endpoint,),
            backend_parameters={},
        ),
    )


def test_kill_running_backends_scopes_to_outgoing_member_endpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [
            {"node_endpoint": "cloud_factory", "unique_id": "cf-1"},
            {"node_endpoint": "voice_deck", "unique_id": "vd-1"},
            {"node_endpoint": "machine_factory", "unique_id": "mf-1"},
        ]
    )
    monkeypatch.setattr(
        "megadesk_contracts.SupervisorClient", lambda *a, **k: client
    )
    engine = DisplayEngine(MagicMock())

    killed = engine._kill_running_backends({"cloud_factory"})

    assert killed == {"cloud_factory"}
    assert client.kills == [("cloud_factory", "cf-1")]


def test_maybe_launch_skips_alive_unless_force_relaunch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [{"node_endpoint": "cloud_factory", "unique_id": "cf-1"}]
    )
    monkeypatch.setattr(
        "megadesk_contracts.SupervisorClient", lambda *a, **k: client
    )
    engine = DisplayEngine(MagicMock())
    member = _member()

    engine._maybe_launch_backend(member)
    assert client.launches == []

    engine._maybe_launch_backend(member, force_relaunch={"cloud_factory"})
    assert len(client.launches) == 1
    assert client.launches[0][0] == "cloud_factory"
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
        "megadesk_contracts.SupervisorClient", lambda *a, **k: _Down()
    )
    engine = DisplayEngine(MagicMock())
    assert engine._kill_running_backends({"cloud_factory"}) == set()


def test_force_relaunch_requests_each_endpoint_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [{"node_endpoint": "cloud_factory", "unique_id": "cf-1"}]
    )
    monkeypatch.setattr(
        "megadesk_contracts.SupervisorClient", lambda *a, **k: client
    )
    engine = DisplayEngine(MagicMock())
    launched: set[str] = set()

    engine._maybe_launch_backend(
        _member("cloud_factory", "a"),
        force_relaunch={"cloud_factory"},
        launched=launched,
    )
    engine._maybe_launch_backend(
        _member("cloud_factory", "b"),
        force_relaunch={"cloud_factory"},
        launched=launched,
    )

    assert [item[0] for item in client.launches] == ["cloud_factory"]
    assert client.launches[0][1]["MEMBER_ID"] == "a"


def test_delete_graph_kills_backends_when_the_board_goes_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeSupervisor(
        [
            {"node_endpoint": "cloud_factory", "unique_id": "cf-1"},
            {"node_endpoint": "voice_deck", "unique_id": "vd-1"},
        ]
    )
    monkeypatch.setattr(
        "megadesk_contracts.SupervisorClient", lambda *a, **k: client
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
    assert client.kills == [("cloud_factory", "cf-1")]
    model.close_all.assert_called_once()


def test_backend_endpoints_for_reads_member_fespec_only() -> None:
    engine = DisplayEngine(MagicMock())
    members = [
        _member("cloud_factory", "a"),
        SimpleNamespace(member_id="b", spec=SimpleNamespace(backends=())),
        SimpleNamespace(member_id="c", spec=None),
    ]
    assert engine._backend_endpoints_for(members) == {"cloud_factory"}
