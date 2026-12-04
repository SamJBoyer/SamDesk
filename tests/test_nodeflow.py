"""Issue dispatch through real runner models and the test Redis."""
from __future__ import annotations

import pytest
from conftest import WORK_CONTRACT_FIELDS
from samdesk_contracts.wire.work import cloud_order_from_work

REPO_URL = "https://github.com/acme/widgets"


def seat(graph, *, route=True, model=""):
    graph.add("git", "GhAccessNode", GIT_URL=REPO_URL)
    graph.add("gate", "IssueSelector")
    graph.wire("git", "repo", "gate")
    if route:
        graph.add("stage", "TaskStage")
        graph.add("factory", "CursorCloudFactory")
        graph.wire("gate", "work_order", "stage")
        graph.wire("stage", "task", "factory")
        if model:
            graph.add("model", "Model", SHORT_LIST=model, CHOSEN=model)
            graph.wire("model", "model", "stage")
    graph.start()
    graph.call("gate", "POLL_REMOTE")


def dispatch(graph, number):
    graph.wait(lambda: str(number) in {row["id"] for row in graph.call("gate", "LIST_TICKETS")})
    return graph.call("gate", "SEND_TICKETS", ticket_id=str(number))


@pytest.mark.parametrize("model", ["grok-4.7", "claude-opus-5-5 effort=xhigh"])
def test_dispatch_writes_the_work_contract(fake_gh, node_graph, workorders, CursorCloudFactory, model):
    body = "Cover the widget module with tests."
    fake_gh.add_issue(41, "add-widget-tests", body)
    CursorCloudFactory.set_input_id("factory")
    CursorCloudFactory.ensure_listen()
    seat(node_graph, model=model)
    assert dispatch(node_graph, 41)
    node_graph.wait(lambda: any(fields.get("when") == "now" for _, fields in workorders()))
    (_, fields), = workorders()
    assert WORK_CONTRACT_FIELDS <= fields.keys()
    assert fields["repo_url"] == fields["what"] == REPO_URL
    assert fields["title"] == "add-widget-tests"
    assert fields["instructions"] == fields["why"] == body
    assert fields["who"] == fields["model"] == model
    assert fields["where"] == "CursorCloudFactory"
    assert fields["issue"] == "41" and fields["auto_pr"] == "true"
    assert fake_gh.issues[0].labels == ("agent-ready",)
    assert all(call[0] == "GET" for call in fake_gh.calls)


@pytest.mark.parametrize("body", ["", "Build this. ![mock](https://github.com/user-attachments/assets/demo-shot)"])
def test_ticket_prompt_and_attachments(fake_gh, node_graph, workorders, CursorCloudFactory, body):
    fake_gh.add_issue(7, "ticket", body)
    CursorCloudFactory.set_input_id("factory")
    CursorCloudFactory.ensure_listen()
    seat(node_graph)
    assert dispatch(node_graph, 7)
    (_, fields), = workorders()
    assert fields["instructions"] == (body or "ticket")
    if body:
        assert cloud_order_from_work(fields)["pictures"] == ["https://github.com/user-attachments/assets/demo-shot"]


def test_no_work_input_does_not_dispatch(fake_gh, node_graph, workorders):
    fake_gh.add_issue(41, "ticket")
    seat(node_graph, route=False)
    assert not dispatch(node_graph, 41)
    assert workorders() == []
    assert "no WORK_ORDER input" in node_graph.state("gate")["status"]
    assert len(node_graph.call("gate", "LIST_TICKETS")) == 1


def test_github_failure_reaches_the_status(fake_gh, node_graph):
    fake_gh.repo_error = "could not resolve to a Repository"
    seat(node_graph, route=False)
    node_graph.wait(lambda: fake_gh.repo_error in node_graph.state("gate")["status"])
    assert node_graph.call("gate", "LIST_TICKETS") == []


def test_t7c_merge_closes_exactly_one_issue(fake_gh) -> None:
    """Merging into dev closes the linked issue. Dismiss does not.

    GitHub only honors ``Closes #N`` on the default branch. The lifecycle
    helper is what actually closes the ticket, and only the one the body names.
    """
    from samdesk_contracts.human_gate import apply_pull_lifecycle

    fake_gh.add_issue(41, "landed")
    fake_gh.add_issue(42, "still-open")
    body = (
        "Shipped.\n\nCloses #41\n"
        "See https://github.com/acme/widgets/issues/42 and https://example.com/a#42\n"
    )
    closed = apply_pull_lifecycle("acme", "widgets", body, merged=True, api=fake_gh)
    assert closed == 1
    assert fake_gh.issue_closes == 1
    landed = next(item for item in fake_gh.issues if item.number == 41)
    other = next(item for item in fake_gh.issues if item.number == 42)
    assert landed.state == "closed"
    assert landed.state_reason == "completed"
    assert other.state == "open"


