"""The node-to-node workflow: Ticket Dispatcher → CursorCloudFactory.

Each test crosses a seam that unit tests on either side cannot reach — a Redis
stream, a GitHub issue list, or a GUI callback. The chain is cut at the Cursor
VM: CursorCloudFactory tests live in ``test_cloudfactory_flow.py``. Here the GUI, the
stream contracts, and ``FakeGh`` stay real.

Scenario numbers are the historical seam labels (T1, T7c, and so on).
"""

from __future__ import annotations

import pytest
from conftest import (
    WORK_CONTRACT_FIELDS,
    attach_factory,
    attach_git,
    attach_model,
    signal_poll,
    wait_delivered,
)

pytestmark = [pytest.mark.canvas, pytest.mark.redis]

REPO_URL = "https://github.com/acme/widgets"


def connect_dispatcher(harness, url: str = REPO_URL, *, factory=False):
    """Drop Ticket Dispatcher and cable a Git node at a repo, as an operator would."""
    dispatcher = harness.drop("TicketDispatcher")
    attach_git(harness, dispatcher, url)
    if factory:
        attach_factory(harness, dispatcher)
    signal_poll(dispatcher)
    return dispatcher


def dispatch(harness, dispatcher, issue_id: int) -> None:
    """Wait for the issue row to appear, then press it."""
    harness.wait_for_widget(dispatcher, f"ticket_btn_{issue_id}")
    dispatcher.click(f"ticket_btn_{issue_id}")


def test_t1_dispatch_writes_the_work_contract(
    fake_gh, harness, workorders
) -> None:
    """Catches a dispatch that never reached a WORK hash."""
    fake_gh.add_issue(41, "add-widget-tests", "Cover the widget module with tests.")

    dispatcher = connect_dispatcher(harness, factory=True)
    stage = harness.driver_for("WorkStage")
    attach_model(harness, stage, "grok-4.7")
    dispatch(harness, dispatcher, 41)

    _order_id, fields = wait_delivered(harness, workorders, harness.driver_for("CursorCloudFactory"))

    assert WORK_CONTRACT_FIELDS <= set(fields), (
        "WORK hash must carry the contract names; "
        f"got {sorted(fields)}"
    )
    assert fields["repo_url"] == REPO_URL
    assert fields["auto_pr"] == "true"
    assert fields["title"] == "add-widget-tests"
    assert fields["instructions"] == "Cover the widget module with tests."
    assert fields["who"] == "grok-4.7"
    assert fields["model"] == "grok-4.7"
    assert fields["what"] == REPO_URL
    assert fields["when"] == "now"
    assert fields["where"] == "CursorCloudFactory"
    assert fields["why"] == "Cover the widget module with tests."
    assert fields["issue"] == "41"
    # Nothing is written to the issue. The WORK hash is the claim.
    issued = next(item for item in fake_gh.issues if item.number == 41)
    assert issued.labels == ("agent-ready",)
    assert all(method == "GET" for method, _path, _query, _body in fake_gh.calls)


def test_t1d_issue_pictures_travel_on_the_work_hash(
    fake_gh, harness, workorders
) -> None:
    from samdesk_contracts.wire.work import cloud_order_from_work

    shot = "https://github.com/user-attachments/assets/demo-shot"
    fake_gh.add_issue(
        41,
        "match-the-mock",
        f"Build this. ![mock]({shot})",
    )

    dispatcher = connect_dispatcher(harness, factory=True)
    attach_model(harness, harness.driver_for("WorkStage"), "grok-4.7")
    dispatch(harness, dispatcher, 41)

    _order_id, fields = wait_delivered(harness, workorders, harness.driver_for("CursorCloudFactory"))
    parsed = cloud_order_from_work(fields)
    assert parsed["pictures"] == [shot]


def test_t1b_issue_without_a_body_falls_back_to_its_title(
    fake_gh, harness, workorders
) -> None:
    fake_gh.add_issue(7, "bodyless-ticket", "")

    dispatcher = connect_dispatcher(harness, factory=True)
    dispatch(harness, dispatcher, 7)

    _order_id, fields = workorders()[0]
    assert fields["instructions"] == "bodyless-ticket"


def test_t2_model_node_reaches_the_payload(fake_gh, harness, workorders) -> None:
    """The model cable, including a parameter, is the who on the package."""
    fake_gh.add_issue(42, "pick-a-model", "Use the fast model.")
    chosen = "claude-opus-5-5 effort=xhigh"

    dispatcher = connect_dispatcher(harness, factory=True)
    attach_model(harness, harness.driver_for("WorkStage"), chosen)
    dispatch(harness, dispatcher, 42)

    _order_id, fields = wait_delivered(harness, workorders, harness.driver_for("CursorCloudFactory"))
    assert fields["who"] == chosen
    assert fields["model"] == chosen
    assert fields["issue"] == "42"


def test_t1u_no_work_sink_does_not_dispatch(fake_gh, harness, workorders) -> None:
    fake_gh.add_issue(41, "add-widget-tests", "Cover the widget module with tests.")

    dispatcher = connect_dispatcher(harness)
    dispatch(harness, dispatcher, 41)

    assert workorders() == []
    assert dispatcher.exists("ticket_btn_41")
    harness.wait_until(
        lambda: "no WHATWHY sink" in dispatcher.get("status_text"),
        message="an unrouted dispatch to say so",
    )


def test_t2b_github_failure_surfaces_in_the_status_widget(fake_gh, harness) -> None:
    fake_gh.repo_error = "could not resolve to a Repository"

    dispatcher = connect_dispatcher(harness)

    harness.wait_until(
        lambda: fake_gh.repo_error in dispatcher.get("status_text"),
        message="the GitHub error to reach the status widget",
    )
    assert not dispatcher.exists("ticket_btn_1")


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


