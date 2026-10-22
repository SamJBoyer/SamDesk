"""The node-to-node workflow: WorkDispatcher → CloudFactory.

Each test crosses a seam that unit tests on either side cannot reach — a Redis
stream, a GitHub issue list, or a GUI callback. The chain is cut at the Cursor
VM: CloudFactory tests live in ``test_cloudfactory_flow.py``. Here the GUI, the
stream contracts, and ``FakeGh`` stay real.

Scenario numbers match the table in `Docs/integration_testing.md`.
"""

from __future__ import annotations

import pytest
from conftest import WORK_CONTRACT_FIELDS, attach_factory, attach_git, signal_poll

pytestmark = [pytest.mark.canvas, pytest.mark.redis]

REPO_URL = "https://github.com/acme/widgets"


def connect_dispatcher(harness, url: str = REPO_URL, *, factory=False):
    """Drop WorkDispatcher and cable a Git node at a repo, as an operator would."""
    dispatcher = harness.drop("work_dispatcher")
    attach_git(harness, dispatcher, url)
    if factory:
        attach_factory(harness, dispatcher)
    signal_poll(dispatcher)
    return dispatcher


def dispatch(
    harness,
    dispatcher,
    issue_id: int,
    *,
    model: str | None = None,
) -> None:
    """Wait for the issue row to appear, optionally pick a model, then press it."""
    harness.wait_for_widget(dispatcher, f"ticket_btn_{issue_id}")
    if model is not None:
        dispatcher.select(f"ticket_model_{issue_id}", model)
    dispatcher.click(f"ticket_btn_{issue_id}")


def test_t1_dispatch_writes_the_work_contract(
    fake_gh, harness, workorders
) -> None:
    """Catches a dispatch that never reached a WORK hash."""
    fake_gh.add_issue(41, "add-widget-tests", "Cover the widget module with tests.")

    dispatcher = connect_dispatcher(harness, factory=True)
    dispatch(harness, dispatcher, 41)

    entries = workorders()
    assert len(entries) == 1, f"expected one WORK hash, got {entries}"
    _order_id, fields = entries[0]

    assert WORK_CONTRACT_FIELDS <= set(fields), (
        "WORK hash must carry the contract names; "
        f"got {sorted(fields)}"
    )
    assert fields["repo_url"] == REPO_URL
    assert fields["auto_pr"] == "true"
    assert fields["title"] == "add-widget-tests"
    assert fields["instructions"] == "Cover the widget module with tests."
    assert fields["model"] == "grok-4.7"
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
    dispatch(harness, dispatcher, 41)

    entries = workorders()
    assert len(entries) == 1
    parsed = cloud_order_from_work(entries[0][1])
    assert parsed["pictures"] == [shot]


def test_t1b_issue_without_a_body_falls_back_to_its_title(
    fake_gh, harness, workorders
) -> None:
    fake_gh.add_issue(7, "bodyless-ticket", "")

    dispatcher = connect_dispatcher(harness, factory=True)
    dispatch(harness, dispatcher, 7)

    _order_id, fields = workorders()[0]
    assert fields["instructions"] == "bodyless-ticket"


def test_t2_per_row_model_combo_reaches_the_payload(
    fake_gh, harness, workorders
) -> None:
    """Catches per-row widget → payload wiring."""
    fake_gh.add_issue(42, "pick-a-model", "Use the fast model.")

    dispatcher = connect_dispatcher(harness, factory=True)
    dispatch(harness, dispatcher, 42, model="high")

    _order_id, fields = workorders()[0]
    assert fields["model"] == "claude-opus-5-5"
    assert fields["issue"] == "42"


def test_t1u_no_work_sink_does_not_dispatch(fake_gh, harness, workorders) -> None:
    fake_gh.add_issue(41, "add-widget-tests", "Cover the widget module with tests.")

    dispatcher = connect_dispatcher(harness)
    dispatch(harness, dispatcher, 41)

    assert workorders() == []
    assert dispatcher.exists("ticket_btn_41")
    harness.wait_until(
        lambda: "no WORK sink" in dispatcher.get("status_text"),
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


