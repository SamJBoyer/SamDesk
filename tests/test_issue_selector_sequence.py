"""Issue Selector layout, the claims a poll reads, and the WHEN cable that polls the git remote.

Canvas tests run a viewer board on an in-process graph runner. The headless
tests run the model on a ``ModelHost`` (the fixtures of ``test_board_models``);
a few older ones still build a bare view on a local model (``offline_preview``).
"""

from __future__ import annotations

import contextlib

import pytest
from conftest import attach_git, signal_poll
from samdesk_ui.cables import pin_tag
from samdesk_contracts.chrome import STATUS_OK
from samdesk_contracts.human_gate import LABEL_AGENT_READY
from samdesk_canvas.testing import FakeGh
from samdesk_canvas.testing.harness import HarnessTimeout
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import work as work_wire
from test_board_models import (  # noqa: F401 - host and server are fixtures
    URL,
    _issue_board,
    _seat_ticket,
    host,
    server,
    state_of,
)
from issue_selector_app import IssueSelector
from issue_selector_model import IssueSelectorModel, IssueTicket

REPO_URL = "https://github.com/acme/widgets"


@pytest.mark.usefixtures("offline_preview")
def test_saved_depth_and_label_come_from_parameters() -> None:
    node = IssueSelector({"ISSUE_LABEL": "docs", "MAX_DEPTH": "5"})
    assert node._label == "docs"
    assert node._max_depth == 5


def test_max_depth_caps_the_well_not_the_list(host) -> None:
    """Fewer tickets than MAX_DEPTH all land; past it every ticket still seats.

    Merge Resolver does not drop, block, or reject the overflow. The visible
    queue cannot grow past the cap, and the extra rows scroll (the well's
    height is ``test_max_depth``).
    """
    from issue_selector_app import DEFAULT_DEPTH, MAX_DEPTH_LIMIT

    assert DEFAULT_DEPTH == 2
    assert MAX_DEPTH_LIMIT == 20
    model = host.add_member(
        "gate", "IssueSelector", IssueSelectorModel, parameters={"MAX_DEPTH": "5"}
    ).model
    host.start()

    model._sync_tickets([IssueTicket(n, f"ticket {n}", "body", "") for n in range(1, 4)])
    assert [row["id"] for row in host.call("gate", "LIST_TICKETS")] == ["1", "2", "3"]
    assert state_of(host, "gate")["max_depth"] == 5

    model._sync_tickets([IssueTicket(n, f"ticket {n}", "body", "") for n in range(1, 8)])
    assert len(host.call("gate", "LIST_TICKETS")) == 7
    assert state_of(host, "gate")["max_depth"] == 5


def _settle(redis_client, issue: int, status: str, *, input: str = "test-factory") -> str:
    """A WORK hash for ``issue`` and the CLOUDFINISHED entry that ended it."""
    order_id = cloud_wire.new_order_id()
    # Nothing subscribes to the input here, so dispatch_work reports the order as
    # undelivered. The WORK hash it wrote is all this helper needs.
    with contextlib.suppress(work_wire.WorkUndelivered):
        work_wire.dispatch_work(
            redis_client,
            input,
            {
                "order_id": order_id,
                "repo_url": REPO_URL,
                "title": "t",
                "instructions": "i",
                "issue": str(issue),
            },
        )
    redis_client.xadd(
        cloud_wire.CLOUDFINISHED_STREAM,
        cloud_wire.cloudfinished_fields(order_id=order_id, status=status),
    )
    return order_id


@pytest.mark.canvas
def test_failed_row_stays_and_names_the_reason(fake_gh, harness, redis_client) -> None:
    """A failed run comes back as the same issue. The tooltip names why. No lamp."""
    fake_gh.add_issue(41, "ready-one", "Do it.")
    fake_gh.add_issue(9, "broke", "Did not.")
    _settle(redis_client, 9, cloud_wire.STATUS_STARTUP_ERROR)

    gate = harness.drop("IssueSelector")
    attach_git(harness, gate, REPO_URL)
    signal_poll(gate)

    harness.wait_for_widget(gate, "ticket_btn_41")
    harness.wait_for_widget(gate, "ticket_fail_9")
    assert gate.exists("ticket_btn_9")
    assert not gate.exists("ticket_lamp_9")
    assert not gate.exists("ticket_lamp_41")
    assert not gate.exists("ticket_fail_41")
    assert "could not start" in gate.get("ticket_btn_9::tip_text")
    assert "broke" in gate.get("ticket_btn_9::tip_text")


def _node_on(redis_client) -> IssueSelector:
    node = IssueSelector()
    node._redis = redis_client
    return node


@pytest.mark.usefixtures("offline_preview")
@pytest.mark.redis
def test_failed_tickets_join_the_list_with_the_reason(redis_client) -> None:
    import samdesk_contracts.human_gate as human_gate

    gh = FakeGh()
    gh.add_issue(41, "ready-one", "Do it.")
    gh.add_issue(9, "broke", "Did not.")
    _settle(redis_client, 9, cloud_wire.STATUS_STARTUP_ERROR)
    node = _node_on(redis_client)
    with gh.install(human_gate):
        ok, tickets, err = node._fetch_labeled("acme", "widgets", LABEL_AGENT_READY)
    assert ok and not err
    by_id = {ticket.id: ticket for ticket in tickets}
    assert by_id[41].failed is False
    assert by_id[9].failed is True
    assert by_id[9].reason == "could not start"


@pytest.mark.usefixtures("offline_preview")
@pytest.mark.redis
def test_taken_tickets_are_not_offered_and_a_fetch_never_writes_to_github(
    redis_client,
) -> None:
    import samdesk_contracts.human_gate as human_gate

    gh = FakeGh()
    gh.add_issue(41, "free", "Do it.")
    gh.add_issue(42, "taken", "Someone has it.")
    gh.add_issue(43, "cancelled", "Was rejected.")
    redis_client.hset(
        cloud_wire.cloudrun_key("bc-live"),
        mapping=cloud_wire.cloudrun_fields(
            order_id="ord-live",
            repo_url=REPO_URL,
            title="taken",
            status=cloud_wire.STATUS_RUNNING,
            issue="42",
            repo="acme/widgets",
        ),
    )
    _settle(redis_client, 43, cloud_wire.STATUS_CANCELLED)
    node = _node_on(redis_client)
    with gh.install(human_gate):
        ok, tickets, err = node._fetch_labeled("acme", "widgets", LABEL_AGENT_READY)
    assert ok and not err
    assert sorted(ticket.id for ticket in tickets) == [41, 43]
    assert all(not ticket.failed for ticket in tickets)
    assert all(method == "GET" for method, _path, _query, _body in gh.calls)


@pytest.mark.usefixtures("offline_preview")
def test_the_board_refuses_to_guess_when_redis_is_unreachable(monkeypatch) -> None:
    import samdesk_contracts.human_gate as human_gate

    gh = FakeGh()
    gh.add_issue(41, "free", "Do it.")
    # Port 1 never listens, whatever Redis the test run has fenced.
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")
    node = IssueSelector()
    assert node._redis is None
    with gh.install(human_gate):
        ok, tickets, err = node._fetch_labeled("acme", "widgets", LABEL_AGENT_READY)
    assert not ok and tickets == []
    assert "Redis" in err


@pytest.mark.canvas
def test_layout_is_one_list_with_the_mux_pins(harness) -> None:
    gate = harness.drop("IssueSelector")
    assert gate.exists("label_combo")
    assert gate.exists("ticket_scroll")
    assert gate.exists("mux")
    assert gate.exists("repo.in")
    assert gate.exists("target.in")
    assert gate.exists("when.in")
    assert gate.exists("work_order.out")
    assert gate.exists("command.out")
    assert gate.exists("target.out")
    assert not gate.exists("why.out")
    assert not gate.exists("sequence_scroll")
    assert gate.exists("max_depth")


@pytest.mark.canvas
def test_when_cable_fetches_the_remote(fake_gh, harness, redis_client) -> None:
    """A parked fetch stays idle until a WHEN cable fires."""
    fake_gh.add_issue(41, "queued-ticket", "Do the thing.")

    gate = harness.drop("IssueSelector")
    attach_git(harness, gate, REPO_URL)
    harness.settle()
    assert "Connected" not in gate.get("status_text")
    assert "factory picks the branch" in gate.get("status_text")

    output = harness.drop("Pulse")
    src = pin_tag(output.tag_prefix, "when", "out")
    dst = pin_tag(gate.tag_prefix, "when", "in")
    harness.board.on_link("graph_editor", (src, dst))
    harness.settle()
    assert harness.board.cables.connected(dst)
    assert "linked" in harness.board.cables.last_note
    linked = next(link for link in harness.board.cables.links.values() if link.dst == dst)
    assert linked.kind == "when"

    git = harness.drop("GhAccessNode")
    before = len(harness.board.cables.links)
    harness.board.on_link(
        "graph_editor", (pin_tag(git.tag_prefix, "repo", "out"), dst)
    )
    harness.settle()
    assert len(harness.board.cables.links) == before
    assert "blocked" in harness.board.cables.last_note

    assert harness.live_model(gate)._current_repo_url == REPO_URL
    assert not gate.exists("ticket_btn_41")
    harness.act(output, "PULSE")

    harness.wait_for_widget(gate, "ticket_btn_41")
    harness.wait_until(
        lambda: "Connected" in gate.get("status_text"), message="the poll's status line"
    )
    assert "WORK_ORDER mode" in gate.get("status_text")


def _pulsed_board(harness, monkeypatch):
    """An Issue Selector (no repo) with a Pulse cabled into WHEN, and a record of its fetches."""
    gate = harness.drop("IssueSelector")
    model = harness.live_model(gate)
    fetched: list[str] = []
    fetch = model._fetch

    def recording_fetch(snapshot):
        fetched.append(snapshot[0])
        return fetch(snapshot)

    # The fetch runs on the runner's worker; record it on the member's own model.
    monkeypatch.setattr(model, "_fetch", recording_fetch)

    output = harness.drop("Pulse")
    src = pin_tag(output.tag_prefix, "when", "out")
    dst = pin_tag(gate.tag_prefix, "when", "in")
    harness.board.on_link("graph_editor", (src, dst))
    harness.settle()
    assert harness.board.cables.connected(dst)
    assert "linked" in harness.board.cables.last_note
    assert fetched == []
    return gate, output, fetched


@pytest.mark.canvas
def test_when_cable_fires_the_when_input(harness, monkeypatch) -> None:
    """A when cable fires Issue Selector's when input, which polls (here with no repo)."""
    gate, output, fetched = _pulsed_board(harness, monkeypatch)

    harness.act(output, "PULSE")
    harness.wait_until(lambda: bool(fetched), message="the WHEN input to poll")
    harness.settle()
    assert set(fetched) == {""}
    assert gate.get("status_text") == "WORK_ORDER mode · needs REPO"


@pytest.mark.canvas
def test_one_pulse_polls_once(harness, monkeypatch) -> None:
    """One pulse into WHEN is one POLL_REMOTE, run once in the runner."""
    _gate, output, fetched = _pulsed_board(harness, monkeypatch)

    harness.act(output, "PULSE")
    harness.wait_until(lambda: bool(fetched), message="the WHEN input to poll")
    # Give a second poll, if one was sent, time to reach the runner's worker.
    with contextlib.suppress(HarnessTimeout):
        harness.wait_until(lambda: len(fetched) > 1, timeout=3.0, screenshot=False)
    harness.settle()
    assert fetched == [""]


def test_the_first_git_url_keeps_the_board(fake_gh, host) -> None:
    """Cabling git records the URL. It does not wipe rows or fetch."""
    model, feed = _issue_board(host)
    host.start()
    model._sync_tickets([IssueTicket(41, "queued", "body", "")])

    feed.put("repo", URL)
    assert model._current_repo_url == URL
    assert [row["id"] for row in host.call("gate", "LIST_TICKETS")] == ["41"]
    host.scheduler.run_for(0.1)
    assert fake_gh.calls == []


def test_a_poll_for_the_previous_repo_does_not_repaint(host) -> None:
    """Moving the gh cable clears the board and drops a late result for the old URL.

    A message with no URL still applies. Previews feed the board that way.
    """
    model, feed = _issue_board(host)
    other = "https://github.com/acme/other"
    feed.put("repo", URL)
    host.start()
    _seat_ticket(model)

    feed.put("repo", other)
    assert model._current_repo_url == other
    assert host.call("gate", "LIST_TICKETS") == []
    assert state_of(host, "gate")["status"] == "WORK_ORDER mode · factory picks the branch"

    model._apply(("sync", [IssueTicket(41, "old", "body", URL)], URL))
    model._apply(("status", "Connected — 1 agent-ready issue(s)", STATUS_OK, URL))
    model._apply(("labels", ["docs"], URL))
    state = state_of(host, "gate")
    assert state["rows"] == []
    assert state["labels"] == ["agent-ready"]
    assert state["status"] == "WORK_ORDER mode · factory picks the branch"

    model._apply(("sync", [IssueTicket(7, "new", "body", other)], other))
    model._apply(("status", "Connected — 1 agent-ready issue(s)", STATUS_OK, other))
    model._apply(("labels", ["docs"], other))
    state = state_of(host, "gate")
    assert [row["id"] for row in state["rows"]] == [7]
    assert "docs" in state["labels"]
    assert state["status"] == "WORK_ORDER mode · Connected — 1 agent-ready issue(s)"

    model._apply(("sync", [IssueTicket(8, "preview", "body", "")]))
    model._apply(("status", "Idle", STATUS_OK))
    state = state_of(host, "gate")
    assert [row["id"] for row in state["rows"]] == [8]
    assert state["status"] == "WORK_ORDER mode · factory picks the branch"

    feed.put("repo", "")
    assert model._current_repo_url == ""
    assert host.call("gate", "LIST_TICKETS") == []
    assert state_of(host, "gate")["status"] == "WORK_ORDER mode · needs REPO"


@pytest.mark.canvas
def test_switching_repos_clears_tickets_before_the_next_poll(
    fake_gh, harness, redis_client
) -> None:
    """The old repo's tickets leave when the cable moves, not on the next poll.

    A late poll result for the old URL is dropped:
    ``test_a_poll_for_the_previous_repo_does_not_repaint``.
    """
    fake_gh.add_issue(41, "queued-ticket", "Do the thing.")
    gate = harness.drop("IssueSelector")
    git = attach_git(harness, gate, REPO_URL)
    signal_poll(gate)
    harness.wait_for_widget(gate, "ticket_btn_41")

    other = "https://github.com/acme/other"
    git.type_into("git_url", other)
    harness.wait_until(
        lambda: not gate.exists("ticket_btn_41"), message="the old repo's tickets to leave"
    )
    harness.settle()

    assert harness.live_model(gate)._current_repo_url == other
    assert "factory picks the branch" in gate.get("status_text")
    assert "Connected" not in gate.get("status_text")
