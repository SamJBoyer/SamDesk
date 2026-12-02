"""A graph switch leaves a running graph's back-ends alone (#502, the rest of #458).

A graph in the running set (``RUNNER:GRAPHS``) runs in a graph runner, which
owns its members' back-ends (it ``ensure``d them, or adopted the ones the
canvas launched with ``LAUNCHREQUEST``). Showing another graph must not send
``KILLREQUEST`` for them: a factory back-end killed mid-run loses its
follow-up (the ``Closes #N`` link and the completion). A graph that is not in
the running set keeps the old keep / kill / relaunch rules
(``tests/test_graph_switch_backends.py``, unchanged).

These are the legacy local board's rules. Since #504 the operator board is a
viewer: switching the view sends nothing at all, whatever the running set
holds (``tests/test_canvas_viewer.py::test_switching_the_view_starts_and_stops_nothing``).
"""

from __future__ import annotations

import pytest

from samdesk_contracts.runner.protocol import GRAPHS_KEY
from test_graph_switch_backends import _FakeSupervisor, _member, _running, _switch


class _Redis:
    def __init__(self, graphs: set[str]) -> None:
        self.graphs = set(graphs)
        self.asked: list[tuple[str, str]] = []

    def sismember(self, key: str, value: str) -> bool:
        self.asked.append((key, value))
        return key == GRAPHS_KEY and value in self.graphs


class _Supervisor(_FakeSupervisor):
    def __init__(self, running, graphs: set[str]) -> None:
        super().__init__(running)
        self.redis = _Redis(graphs)


def test_switching_away_from_a_running_graph_kills_none_of_its_back_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _Supervisor(
        [
            _running("CursorCloudFactory", "cf-1", MEMBER_ID="m-1"),
            _running("CursorRemoteFactory", "rf-1", MEMBER_ID="m-2"),
        ],
        graphs={"old"},
    )

    _switch(
        monkeypatch,
        client,
        [_member("CursorCloudFactory", "m-1"), _member("CursorRemoteFactory", "m-2")],
        [_member("CursorCloudFactory", "m-9")],
    )

    assert client.redis.asked == [(GRAPHS_KEY, "old")]
    assert client.kills == []
    # The incoming graph still gets its own back-end.
    assert [(endpoint, params["MEMBER_ID"]) for endpoint, params in client.launches] == [
        ("CursorCloudFactory", "m-9")
    ]


def test_a_graph_outside_the_running_set_switches_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _Supervisor(
        [_running("CursorCloudFactory", "cf-1", MEMBER_ID="m-1")],
        graphs={"some-other-graph"},
    )

    _switch(monkeypatch, client, [_member("CursorCloudFactory", "m-1")], [_member("CursorCloudFactory", "m-2")])

    assert client.kills == [("CursorCloudFactory", "cf-1")]


def test_an_unreadable_running_set_switches_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Down:
        def sismember(self, key: str, value: str) -> bool:
            raise ConnectionError("down")

    client = _Supervisor([_running("CursorCloudFactory", "cf-1", MEMBER_ID="m-1")], graphs=set())
    client.redis = _Down()  # type: ignore[assignment]

    _switch(monkeypatch, client, [_member("CursorCloudFactory", "m-1")], [_member("CursorCloudFactory", "m-2")])

    assert client.kills == [("CursorCloudFactory", "cf-1")]
