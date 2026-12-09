"""Models of the boards (#500): IssueSelector, BranchSelector, MergeResolver.

Headless: each model runs on a ``samdesk_runtime.ModelHost`` with no Dear
PyGui, no canvas and no real Redis, as a graph runner hosts it. GitHub is the
repo's ``fake_gh``; WORK hashes go to ``tests/fake_redis``; the claims reader
is replaced per test (the real one scans Redis streams). A graph runner is the
only host of these models; the canvas views (``samdesk_ui.board``) draw their
published state. The view and wiring tests are ``test_issue_selector_*``,
``test_branch_selector``, ``test_merge_resolver_target``, ``test_humangate_flow``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping

import pytest

from fake_redis import FakeServer
from samdesk_contracts.actions import PinSpec
from samdesk_contracts.runner.board import clamp_depth, row_id
from samdesk_contracts.runner.model import ModelContext, NodeModel, check_model_class
from samdesk_contracts.runner.protocol import E_CONFLICT
from samdesk_contracts.wire.claims import CLAIMED, FAILED
from samdesk_contracts.wire.work import FIXES_PR_FIELD, load_work
from samdesk_runtime import ModelHost, RunnerError, Scheduler

import issue_selector_model
import merge_resolver_model
from branch_selector_model import BranchSelectorModel
from issue_selector_model import IssueSelectorModel, IssueTicket
from merge_resolver_model import MergeResolverModel

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"

MODELS = {
    "IssueSelector": IssueSelectorModel,
    "BranchSelector": BranchSelectorModel,
    "MergeResolver": MergeResolverModel,
}

URL = "https://github.com/acme/widgets"
WAIT = 5.0


def conn(src: str, src_pin: str, dst: str, dst_pin: str, kind: str) -> dict[str, Any]:
    return {
        "src": {"member_id": src, "name": src_pin, "role": "out"},
        "dst": {"member_id": dst, "name": dst_pin, "role": "in"},
        "kind": kind,
    }


class Feed(NodeModel):
    """Stands in for a GhAccessNode: writes the repo and target a board reads, and pulses WHEN."""

    node_name = "Feed"
    pins = (
        PinSpec("repo", "repo", "out"),
        PinSpec("target", "target", "out"),
        PinSpec("when", "when", "out"),
    )

    def state(self) -> dict[str, Any]:
        return {}

    def restore(self, state: Mapping[str, Any]) -> None:
        pass

    def put(self, pin: str, value: Any) -> None:
        self.emit_value(pin, value)

    def pulse(self) -> None:
        self.emit_when("when")


class Recorder(NodeModel):
    """Records every value and WHEN that reaches it, in arrival order."""

    node_name = "Recorder"
    pins = (
        PinSpec("command", "command", "in"),
        PinSpec("target", "target", "in"),
        PinSpec("when", "when", "in"),
    )
    on_pulse: Any = None

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.events: list[tuple] = []

    def state(self) -> dict[str, Any]:
        return {}

    def restore(self, state: Mapping[str, Any]) -> None:
        pass

    def on_value(self, pin: str, value: Any) -> None:
        self.events.append(("value", pin, value))

    def on_when(self, pin: str) -> None:
        extra = self.on_pulse() if callable(self.on_pulse) else None
        self.events.append(("when", pin) if extra is None else ("when", pin, extra))


class Client:
    """A Redis client the claims reader is never really given (it is replaced)."""

    def __init__(self) -> None:
        self.closed = False

    def ping(self) -> bool:
        return True

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest.fixture
def host(server: FakeServer):
    scheduler = Scheduler(redis_factory=server.client, name="test")
    yield ModelHost("boards", scheduler, redis_url="redis://fake")
    scheduler.close()


@pytest.fixture
def claims(monkeypatch: pytest.MonkeyPatch):
    """Replace the claims reader on both claim-reading models. ``table`` is what it answers."""
    table: dict[int, tuple[str, str]] = {}
    seen: list[set[str]] = []

    def issue_claims(_client, _owner, _repo, sent, **_kw):
        seen.append(set(sent))
        return dict(table)

    for module in (issue_selector_model, merge_resolver_model):
        monkeypatch.setattr(module, "issue_claims", issue_claims)
        monkeypatch.setattr(module, "redis_connect", lambda _url=None: Client())
    return table, seen


def state_of(host: ModelHost, member: str) -> dict[str, Any]:
    return host.snapshot(member)["state"]


# --- the contract ---------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(MODELS))
def test_every_model_fits_the_contract(name: str) -> None:
    cls = MODELS[name]
    assert check_model_class(cls) == []
    assert cls.node_name == name


@pytest.mark.parametrize("name", sorted(MODELS))
def test_the_model_declares_the_same_pins_and_actions_as_the_view(name: str) -> None:
    from samdesk_contracts.discovery import node_module

    entry = node_module(name)
    spec = entry.get_model_spec()
    assert spec.name == name and spec.model is MODELS[name]
    actions = __import__(f"{entry.__name__.removesuffix('_node')}_actions")
    assert spec.model.pins == actions.PINS
    assert spec.model.actions == actions.ACTIONS


def test_loading_the_model_specs_imports_no_dear_pygui() -> None:
    """The runner imports each entry module for ``get_model_spec``; the view stays unloaded."""
    names = sorted(MODELS)
    code = (
        "import sys\n"
        "from samdesk_contracts.discovery import load_model_spec\n"
        "from samdesk_contracts.runner.model import check_model_class\n"
        f"for name in {names!r}:\n"
        "    spec = load_model_spec(name)\n"
        "    assert spec is not None and spec.name == name, name\n"
        "    assert check_model_class(spec.model) == [], name\n"
        "leaked = sorted(m for m in sys.modules if m.split('.')[0] in "
        "{'dearpygui', 'samdesk_ui', 'samdesk_canvas', 'samdesk_engine'} or m.endswith('_app'))\n"
        "print(','.join(leaked))\n"
    )
    env = {
        "PYTHONPATH": str(SOURCE / "contracts"),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "SAMDESK_LOGS_ROOT": os.environ.get("SAMDESK_LOGS_ROOT", ""),
    }
    out = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


def test_the_runner_catalog_finds_the_boards() -> None:
    from samdesk_runtime.runner.catalog import ModelCatalog

    catalog = ModelCatalog()
    for name, cls in MODELS.items():
        entry = catalog.lookup(name)
        assert entry.model is cls and not entry.failed and entry.problem == "", name


def test_board_helpers_moved_to_contracts_keep_their_answers() -> None:
    from samdesk_ui import board

    assert board.clamp_depth is clamp_depth and board.row_id is row_id
    assert clamp_depth("") == 2 and clamp_depth(0) == 1 and clamp_depth(99) == 20
    assert row_id("#12") == 12 and row_id(True) is None and row_id("0") is None


# --- Issue Selector -----------------------------------------------------------------


def _issue_board(host: ModelHost, parameters: Mapping[str, str] | None = None) -> tuple[Any, Any]:
    board = host.add_member("gate", "IssueSelector", IssueSelectorModel, parameters=dict(parameters or {}))
    feed = host.add_member("feed", "Feed", Feed).model
    host.connect(conn("feed", "repo", "gate", "repo", "repo"))
    host.connect(conn("feed", "target", "gate", "target", "target"))
    host.connect(conn("feed", "when", "gate", "when", "when"))
    return board.model, feed


def _seat_ticket(model: IssueSelectorModel, number: int = 41) -> None:
    model._sync_tickets([IssueTicket(number, "queued-ticket", "Do the thing.", URL)])


def test_issue_selector_polls_labeled_issues_and_hides_claimed_ones(fake_gh, host, claims) -> None:
    table, seen = claims
    fake_gh.labels = ["agent-ready", "docs"]
    fake_gh.add_issue(41, "free", "Do it.")
    fake_gh.add_issue(42, "taken", "Someone has it.")
    fake_gh.add_issue(9, "broke", "Did not.")
    table.update({42: (CLAIMED, ""), 9: (FAILED, "could not start")})
    model, feed = _issue_board(host)
    feed.put("repo", URL)
    host.start()
    assert state_of(host, "gate")["status"] == "WORK_ORDER mode · factory picks the branch"

    feed.pulse()  # the WHEN input is POLL_REMOTE
    assert host.scheduler.run_until(lambda: state_of(host, "gate")["rows"], timeout=WAIT)
    listed = {row["id"]: row for row in host.call("gate", "LIST_TICKETS")}
    assert sorted(listed) == ["41", "9"]
    assert listed["9"]["failed"] == "1" and listed["9"]["reason"] == "could not start"
    state = state_of(host, "gate")
    assert state["conn"] == "connected"
    assert state["status"] == "WORK_ORDER mode · Connected — 1 agent-ready issue(s), 1 failed"
    assert "docs" in state["labels"]
    assert seen == [set()]


def test_issue_selector_rows_carry_each_issues_own_url(fake_gh, host, claims) -> None:
    fake_gh.add_issue(41, "first", "One.")
    fake_gh.add_issue(42, "second", "Two.")
    _model, feed = _issue_board(host)
    feed.put("repo", URL)
    host.start()
    host.call("gate", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: len(state_of(host, "gate")["rows"]) == 2, timeout=WAIT)
    urls = {row["id"]: row["url"] for row in host.call("gate", "LIST_TICKETS")}
    assert urls == {"41": f"{URL}/issues/41", "42": f"{URL}/issues/42"}


def test_issue_selector_row_url_falls_back_to_the_repo(fake_gh, host, claims, monkeypatch) -> None:
    fake_gh.add_issue(41, "bare", "No url in the payload.")
    monkeypatch.setattr(
        fake_gh,
        "_list_issues",
        lambda _query: (True, [{"number": 41, "title": "bare", "body": "x"}], ""),
    )
    _model, feed = _issue_board(host)
    feed.put("repo", URL)
    host.start()
    host.call("gate", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: state_of(host, "gate")["rows"], timeout=WAIT)
    assert [row["url"] for row in host.call("gate", "LIST_TICKETS")] == [URL]


def test_issue_selector_refuses_to_guess_without_redis(fake_gh, host, monkeypatch) -> None:
    fake_gh.add_issue(41, "free", "Do it.")
    monkeypatch.setattr(issue_selector_model, "redis_connect", lambda _url=None: None)
    _model, feed = _issue_board(host)
    feed.put("repo", URL)
    host.start()
    host.call("gate", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: state_of(host, "gate")["conn"] == "error", timeout=WAIT)
    state = state_of(host, "gate")
    assert state["rows"] == []
    assert "Redis unavailable" in state["status"]


@pytest.mark.parametrize(
    ("mode", "pin", "value"),
    [("command", "command", "queued-ticket\n\nDo the thing."), ("target", "target", "#41")],
)
def test_issue_selector_fires_when_after_the_text_output(host, mode: str, pin: str, value: str) -> None:
    model, feed = _issue_board(host)
    sink = host.add_member("sink", "Recorder", Recorder).model
    host.call("gate", "set_mode", {"mode": mode})
    host.connect(conn("gate", pin, "sink", pin, pin))
    host.connect(conn("gate", "when", "sink", "when", "when"))
    feed.put("repo", URL)
    host.start()
    _seat_ticket(model)

    assert host.call("gate", "SEND_TICKETS", {"ticket_id": "41"}) is True
    assert sink.events == [("value", pin, value), ("when", "when")]
    # Not a dispatch: the ticket stays and nothing is claimed.
    assert [row["id"] for row in host.call("gate", "LIST_TICKETS")] == ["41"]
    assert model._sessions.sent == {}


def test_issue_selector_dispatches_the_work_order_before_when(host, server: FakeServer) -> None:
    model, feed = _issue_board(host)
    host.add_member("factory", "CursorCloudFactory", None)  # back-end-only: no model
    sink = host.add_member("sink", "Recorder", Recorder).model
    host.connect(conn("gate", "work_order", "factory", "work_order", "work_order"))
    host.connect(conn("gate", "when", "sink", "when", "when"))
    server.client().pubsub().subscribe("WORK:factory")
    sink.on_pulse = lambda: sorted(key for key in server.hashes if key.startswith("WORK:"))
    feed.put("repo", URL)
    feed.put("target", "feature")
    host.start()
    _seat_ticket(model)

    assert host.call("gate", "SEND_TICKETS", {"ticket_id": "41"}) is True
    (order_key,) = [key for key in server.hashes if key.startswith("WORK:")]
    assert sink.events == [("when", "when", [order_key])]  # the hash existed when WHEN ran
    fields = load_work(server.client(), order_key)
    assert fields["ref"] == "feature"
    assert fields["issue"] == "41" and fields["instructions"] == "Do the thing."
    assert fields["repo_url"] == URL and fields["graphtype"] == "CursorCloudFactory"
    assert host.call("gate", "LIST_TICKETS") == []
    assert set(model._sessions.sent) == {fields["order_id"]}
    assert state_of(host, "gate")["sent"].keys() == {fields["order_id"]}


def test_issue_selector_a_press_that_does_not_send_fires_nothing(host) -> None:
    model, feed = _issue_board(host)
    sink = host.add_member("sink", "Recorder", Recorder).model
    host.connect(conn("gate", "when", "sink", "when", "when"))
    host.start()
    model._sync_tickets([IssueTicket(41, "queued-ticket", "Do the thing.", "")])

    assert host.call("gate", "SEND_TICKETS", {"ticket_id": "41"}) is False  # no REPO
    assert host.call("gate", "SEND_TICKETS", {"ticket_id": "999"}) is False  # not on the board
    feed.put("repo", URL)
    assert host.call("gate", "SEND_TICKETS", {"ticket_id": "41"}) is False  # no WORK_ORDER cable
    assert sink.events == []
    assert state_of(host, "gate")["status"] == "WORK_ORDER mode · no WORK_ORDER input"


def test_issue_selector_parked_ring_positions_refuse_a_cable(host) -> None:
    _model, _feed = _issue_board(host)
    host.add_member("sink", "Recorder", Recorder)
    host.add_member("factory", "CursorCloudFactory", None)
    with pytest.raises(RunnerError) as refused:
        host.connect(conn("gate", "command", "sink", "command", "command"))
    assert refused.value.code == E_CONFLICT and "parked" in refused.value.detail
    host.connect(conn("gate", "work_order", "factory", "work_order", "work_order"))

    assert host.call("gate", "set_mode", {"mode": "command"}) == "command"
    assert host.snapshot("gate")["parameters"]["MUX"] == "command"
    host.connect(conn("gate", "command", "sink", "command", "command"))
    with pytest.raises(RunnerError):
        host.connect(conn("gate", "target", "sink", "target", "target"))
    # The TARGET input is not on the ring.
    assert host.member("gate").model.pin_live("target", "in") is True


def test_issue_selector_saved_mode_and_label_come_from_parameters(host) -> None:
    model = host.add_member(
        "gate", "IssueSelector", IssueSelectorModel,
        parameters={"ISSUE_LABEL": "docs", "MAX_DEPTH": "50", "MUX": "target"},
    ).model
    assert model._label == "docs" and model._mode == "target" and model._max_depth == 20
    assert host.snapshot("gate")["parameters"] == {"ISSUE_LABEL": "docs", "MAX_DEPTH": "20", "MUX": "target"}
    assert model.pin_live("target", "out") and not model.pin_live("work_order", "out")
    assert state_of(host, "gate")["status"] == "TARGET mode · needs REPO"


def test_issue_selector_a_new_repo_clears_the_board_and_drops_a_late_result(host) -> None:
    model, feed = _issue_board(host)
    feed.put("repo", URL)
    host.start()
    _seat_ticket(model)
    feed.put("repo", "https://github.com/acme/other")
    assert host.call("gate", "LIST_TICKETS") == []
    model._apply(("sync", [IssueTicket(41, "old", "", URL)], URL))  # in flight for the old repo
    assert host.call("gate", "LIST_TICKETS") == []
    assert state_of(host, "gate")["status"] == "WORK_ORDER mode · factory picks the branch"


def test_issue_selector_relabel_clears_the_board(host) -> None:
    model, feed = _issue_board(host)
    host.start()
    _seat_ticket(model)
    assert host.call("gate", "CHANGE_TARGET_LABEL", {"label": "docs"}) is True
    assert host.call("gate", "LIST_TICKETS") == []
    assert host.snapshot("gate")["parameters"]["ISSUE_LABEL"] == "docs"
    assert host.call("gate", "CHANGE_TARGET_LABEL", {"label": "  "}) is True
    assert model._label == "agent-ready"


def test_issue_selector_session_claims_survive_a_restore(host) -> None:
    model, _feed = _issue_board(host)
    model._remember_orders(["ord-1"])
    state = model.state()
    fresh = IssueSelectorModel(model.ctx)
    fresh.restore(state)
    assert set(fresh._sessions.live()) == {"ord-1"}
    fresh.restore({"sent": {"old": 10 * 60 * 60}, "rows": "junk"})
    assert "old" not in fresh._sessions.live()


# --- Branch Selector ----------------------------------------------------------------


def _stock(fake_gh) -> None:
    fake_gh.branches = ["main", "green-b", "red-b", "pending-b"]
    fake_gh.add_pull_request(11, head="green-b", mergeable=True, title="clean")
    fake_gh.add_pull_request(12, head="red-b", mergeable=False, title="stuck")
    fake_gh.add_pull_request(13, head="pending-b", mergeable=None, title="scoring")


def _branch_board(host: ModelHost) -> tuple[Any, Any, Any]:
    model = host.add_member("board", "BranchSelector", BranchSelectorModel).model
    feed = host.add_member("feed", "Feed", Feed).model
    sink = host.add_member("sink", "Recorder", Recorder).model
    host.connect(conn("feed", "repo", "board", "repo", "repo"))
    host.connect(conn("board", "target", "sink", "target", "target"))
    host.connect(conn("board", "when", "sink", "when", "when"))
    return model, feed, sink


def test_branch_selector_filters_and_broadcasts_target_then_when(fake_gh, host) -> None:
    _stock(fake_gh)
    _model, feed, sink = _branch_board(host)
    feed.put("repo", URL)
    host.start()
    host.call("board", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: state_of(host, "board")["conn"] == "connected", timeout=WAIT)
    names = lambda: [row["id"] for row in host.call("board", "LIST_TICKETS")]  # noqa: E731
    assert names() == ["main", "green-b", "red-b", "pending-b"]
    assert host.call("board", "SET_GREEN_BOX", {"value": True}) is False  # PR is off
    assert host.call("board", "SET_PR_BOX", {"value": True}) is True
    assert names() == ["green-b", "red-b", "pending-b"]
    assert host.call("board", "SET_GREEN_BOX", {"value": True}) is True
    assert names() == ["green-b"]
    assert host.snapshot("board")["parameters"] == {"PR": "1", "GREEN": "1", "RED": "0", "MAX_DEPTH": "2"}
    assert state_of(host, "board")["status"] == "Connected — 1 branch"
    lamps = {row["branch"]: row["lamp"] for row in state_of(host, "board")["rows"]}
    assert lamps == {"green-b": "success"}

    assert host.call("board", "SEND_TICKETS", {"ticket_id": "main"}) is False  # filtered off
    assert sink.events == []
    assert host.call("board", "SEND_TICKETS", {"ticket_id": "green-b"}) is True
    assert sink.events == [("value", "target", "green-b"), ("when", "when")]


def test_branch_selector_keeps_its_list_on_a_rate_limit(fake_gh, host) -> None:
    fake_gh.branches = ["main", "topic"]
    model, feed, _sink = _branch_board(host)
    feed.put("repo", URL)
    host.start()
    host.call("board", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: model._branches == ["main", "topic"], timeout=WAIT)
    fake_gh.rate_limited = True
    host.call("board", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: state_of(host, "board")["conn"] == "error", timeout=WAIT)
    assert model._branches == ["main", "topic"]
    assert state_of(host, "board")["status"] == "Rate limit exceeded"


# --- Merge Resolver -----------------------------------------------------------------


def _merge_board(host: ModelHost) -> tuple[Any, Any]:
    model = host.add_member("merge", "MergeResolver", MergeResolverModel).model
    feed = host.add_member("feed", "Feed", Feed).model
    host.add_member("factory", "CursorCloudFactory", None)
    host.connect(conn("feed", "repo", "merge", "repo", "repo"))
    host.connect(conn("feed", "target", "merge", "target", "target"))
    host.connect(conn("merge", "work_order", "factory", "work_order", "work_order"))
    return model, feed


def test_merge_resolver_lists_the_target_base_and_dispatches_a_fix_once(
    fake_gh, host, server: FakeServer, claims
) -> None:
    table, seen = claims
    fake_gh.add_merge_fail(15, "ark", f"{URL}/pull/15", base="main", branch="fix-ark")
    fake_gh.add_merge_fail(16, "desk", f"{URL}/pull/16", base="dev", branch="fix-desk")
    model, feed = _merge_board(host)
    server.client().pubsub().subscribe("WORK:factory")
    feed.put("repo", URL)
    feed.put("target", "main")
    host.start()
    host.call("merge", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: state_of(host, "merge")["rows"], timeout=WAIT)
    assert [row["id"] for row in host.call("merge", "LIST_TICKETS")] == ["15"]
    state = state_of(host, "merge")
    assert "base main" in state["lamp_tip"] and state["base_face"] == "main"

    assert host.call("merge", "SEND_TICKET", {"ticket_id": "15"}) is True
    (order_key,) = [key for key in server.hashes if key.startswith("WORK:")]
    fields = load_work(server.client(), order_key)
    assert fields["ref"] == "fix-ark" and fields[FIXES_PR_FIELD] == "15"
    assert "into `main`" in fields["instructions"]
    assert host.call("merge", "LIST_TICKETS") == []
    assert host.call("merge", "SEND_TICKET", {"ticket_id": "15"}) is False
    assert "1 fixing" in state_of(host, "merge")["status"]

    # A later poll still sees the conflict. The claims reader is handed the
    # order this model sent (the real one reads its WORK hash) and holds it.
    table[15] = (CLAIMED, "")
    host.call("merge", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: len(seen) == 2, timeout=WAIT)
    host.scheduler.run_for(0.1)
    assert host.call("merge", "LIST_TICKETS") == []
    assert fields["order_id"] in seen[-1]


def test_merge_resolver_an_issue_target_lists_every_base(fake_gh, host, claims) -> None:
    fake_gh.add_merge_fail(15, "ark", base="main", branch="fix-ark")
    fake_gh.add_merge_fail(16, "desk", base="dev", branch="fix-desk")
    _model, feed = _merge_board(host)
    feed.put("repo", URL)
    feed.put("target", "#15")
    host.start()
    host.call("merge", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: len(state_of(host, "merge")["rows"]) == 2, timeout=WAIT)
    state = state_of(host, "merge")
    assert "#15 is an issue, not a branch" in state["lamp_tip"] and state["base_face"] == "every base"


def test_merge_resolver_a_failed_fix_comes_back_with_its_reason(fake_gh, host, claims) -> None:
    table, _seen = claims
    fake_gh.add_merge_fail(15, "ark", base="main", branch="fix-ark")
    table[15] = (FAILED, "run failed")
    _model, feed = _merge_board(host)
    feed.put("repo", URL)
    host.start()
    host.call("merge", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: state_of(host, "merge")["rows"], timeout=WAIT)
    (row,) = state_of(host, "merge")["rows"]
    assert row["enabled"] is True and "last fix: run failed" in row["tip"]


def test_merge_resolver_open_conflicts_are_a_warning_and_a_fault_is_a_failure(
    fake_gh, host, claims
) -> None:
    fake_gh.add_merge_fail(15, "ark", base="main", branch="fix-ark")
    _model, feed = _merge_board(host)
    feed.put("repo", URL)
    host.start()
    host.call("merge", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: state_of(host, "merge")["rows"], timeout=WAIT)
    state = state_of(host, "merge")
    assert state["status"].startswith("Connected") and "1 conflict" in state["status"]
    assert state["tone"] == "warning"

    # A real fault stays a failure.
    fake_gh.rate_limited = True
    host.call("merge", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: state_of(host, "merge")["conn"] == "error", timeout=WAIT)
    assert state_of(host, "merge")["tone"] == "failure"
