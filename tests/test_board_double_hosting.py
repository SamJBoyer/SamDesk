"""The double-hosting rule for boards (#500; runner.md, "Boards").

Until the cutover a graph listed in ``RUNNER:GRAPHS`` also runs in a graph
runner, so a canvas-hosted board would claim and dispatch a second time. The
canvas copy stays passive while its graph is in the running set. No Dear PyGui
context: the views are built only as far as their hosted models (no widgets).
"""

from __future__ import annotations

from typing import Any

import pytest

from samdesk_contracts.runner.board import PASSIVE_NOTE
from samdesk_contracts.runner.protocol import GRAPHS_KEY
from samdesk_ui.cables import bind_graph, pin_tag
from preview_binding import runner_owns_graph

URL = "https://github.com/acme/widgets"
TAG = "samdesk::gate"


class Bus:
    """The slice of ``GraphBus`` a hosted board touches."""

    def __init__(self, graph: str) -> None:
        self.graph = graph
        self.writes: list[tuple[str, Any]] = []
        self.emits: list[str] = []
        self.outgoing: dict[str, Any] = {}

    def graph_name(self) -> str:
        return self.graph

    def write(self, pin: str, value: Any) -> None:
        self.writes.append((pin, value))

    def emit(self, pin: str) -> None:
        self.emits.append(pin)

    def connected(self, pin: str) -> bool:
        return pin == pin_tag(TAG, "repo", "in")

    def read(self, pin: str, default: Any = None) -> Any:
        return URL if self.connected(pin) else default


class Graphs:
    """A Redis client that answers ``SISMEMBER RUNNER:GRAPHS``."""

    def __init__(self, *running: str) -> None:
        self.running = set(running)

    def sismember(self, key: str, member: str) -> bool:
        assert key == GRAPHS_KEY
        return member in self.running

    def close(self) -> None:
        pass


class Down:
    def sismember(self, key: str, member: str) -> bool:
        raise ConnectionError("redis down")


@pytest.fixture
def bus():
    graph = Bus("flow")
    bind_graph(graph)
    yield graph
    bind_graph(None)


def test_runner_owns_graph_reads_the_running_set() -> None:
    assert runner_owns_graph(Graphs("flow"), "flow") is True
    assert runner_owns_graph(Graphs("other"), "flow") is False
    assert runner_owns_graph(Graphs("flow"), "") is False
    assert runner_owns_graph(Down(), "flow") is False  # no Redis: no runner dispatches either
    assert runner_owns_graph(None, "flow") is False


def test_an_issue_selector_in_a_running_graph_stays_passive(bus: Bus) -> None:
    import issue_selector_app as app
    from issue_selector_app import IssueTicket

    node = app.IssueSelector({"MUX": "command"})
    node._root_tag = TAG
    graphs = Graphs("flow")
    node.hosted._redis_client = graphs
    try:
        node._sync_tickets([IssueTicket(41, "fix it", "the body", URL)])
        assert node.send_tickets(41) is False
        assert node.model.passive == PASSIVE_NOTE.format(graph="flow")
        assert node.state()["status"] == PASSIVE_NOTE.format(graph="flow")
        assert bus.writes == [] and bus.emits == []
        node.poll_remote()
        assert node.model._inflight is False and node.model._poll_pending is False

        graphs.running.clear()  # the graph left the running set
        node.hosted._owned = (float("-inf"), False)  # the cached answer is old
        assert node.send_tickets(41) is True
        assert node.model.passive == ""
        assert bus.writes[-1] == (pin_tag(TAG, "command", "out"), "fix it\n\nthe body")
        assert bus.emits == [pin_tag(TAG, "when", "out")]
    finally:
        node.shutdown()


@pytest.mark.parametrize("module", ["branch_selector_app", "merge_resolver_app"])
def test_the_other_boards_refuse_a_press_while_passive(bus: Bus, module: str) -> None:
    import importlib

    app = importlib.import_module(module)
    cls = app.BranchSelector if module == "branch_selector_app" else app.MergeResolver
    node = cls()
    node._root_tag = TAG
    node.hosted._redis_client = Graphs("flow")
    try:
        if module == "branch_selector_app":
            node._current_repo_url = URL
            node._branches = ["main"]
            assert node.send_tickets("main") is False
        else:
            node._current_repo_url = URL
            node._rows[12] = app.GateRow(12, "stuck", f"{URL}/pull/12", "fix", "dev")
            assert node.send_ticket(12) is False
            assert 12 not in node._stale
        assert node.model.passive == PASSIVE_NOTE.format(graph="flow")
        assert bus.writes == [] and bus.emits == []
    finally:
        node.shutdown()


def test_no_graph_name_is_never_passive() -> None:
    import issue_selector_app as app

    node = app.IssueSelector()
    try:
        node._check_passive(now=True)
        assert node.model.passive == ""
    finally:
        node.shutdown()


@pytest.fixture(autouse=True)
def preview_models():
    from preview_binding import bind_preview_models

    with bind_preview_models():
        yield
