"""Human gates: Issue Selector still tracks issue labels; Merge Resolver tracks PRs.

Merge Resolver is the reason CursorCloudFactory learned an optional ``ref``. A merge
conflict lives on the pull request's branch, so an order that starts from ``dev``
produces a fix nobody can merge. These tests cross the whole path a gate uses to
learn that branch: GitHub's ``mergeable`` field, the PR list in
``samdesk_contracts.human_gate``, and the order that comes out the other side.

`FakeGh` stands in for GitHub. The canvas tests run a viewer board on an
in-process graph runner with real Redis. The headless tests run Merge
Resolver's model on a ``ModelHost`` (the fixtures of ``test_board_models``),
where the claims reader is replaced and a poll can be stepped.

Scenario numbers are the historical seam labels (H1, H3, and so on).
"""

from __future__ import annotations

import pytest
from conftest import WORK_CONTRACT_FIELDS, attach_factory, attach_git, signal_poll
from samdesk_contracts.wire.claims import CLAIMED
from test_board_models import (  # noqa: F401 - host, server and claims are fixtures
    WAIT,
    _merge_board,
    claims,
    host,
    server,
    state_of,
)

from merge_resolver_model import GateRow

REPO_URL = "https://github.com/acme/widgets"
REPO = "widgets"
PR_URL = "https://github.com/acme/widgets/pull/12"
BRANCH = "cursor/add-widget-tests-ed2e"


def on_canvas(test):
    """A viewer canvas on an in-process runner, with real Redis."""
    return pytest.mark.redis(pytest.mark.canvas(test))


def connect_gate(harness, node: str, url: str = REPO_URL, *, factory=False):
    driver = harness.drop(node)
    attach_git(harness, driver, url)
    if factory:
        attach_factory(harness, driver)
    if node in ("IssueSelector", "MergeResolver"):
        signal_poll(driver)
    return driver


def press_row(harness, gate, issue_id: int) -> None:
    harness.wait_for_widget(gate, f"issue_btn_{issue_id}")
    harness.wait_until(
        lambda: gate.label(f"issue_btn_{issue_id}") != "",
        message="the row to know which branch it is about",
    )
    gate.click(f"issue_btn_{issue_id}")
    harness.settle()


# --- H1: the target label ---------------------------------------------------


@on_canvas
def test_h1_the_gate_offers_the_labels_the_repo_actually_has(
    fake_gh, harness
) -> None:
    """A gate that only ever showed its default could not be retargeted."""
    fake_gh.labels = ["agent-ready", "docs", "needs-a-human"]

    gate = connect_gate(harness, "IssueSelector")

    harness.wait_until(
        lambda: "docs" in gate.items("label_combo"),
        message="the label dropdown to fill from the repo",
    )
    assert gate.get("label_combo") == "agent-ready"


@on_canvas
def test_h1b_retargeting_the_label_changes_which_issues_are_listed(
    fake_gh, harness, redis_client
) -> None:
    fake_gh.labels = ["agent-ready", "docs"]
    fake_gh.add_issue(41, "add-widget-tests", "Cover the widget module.")
    fake_gh.add_issue(50, "stuck", "A docs ticket.", labels=("docs",))

    gate = connect_gate(harness, "IssueSelector")
    harness.wait_for_widget(gate, "ticket_btn_41")

    gate.select("label_combo", "docs")
    signal_poll(gate)

    harness.wait_for_widget(gate, "ticket_btn_50")
    assert not gate.exists("ticket_btn_41"), (
        "rows from the previous label must go with it"
    )


@on_canvas
def test_h1c_a_ticket_that_loses_the_label_leaves_the_board(
    fake_gh, harness, redis_client
) -> None:
    """Each pull is a snapshot; unlabeled issues are dead and must drop."""
    fake_gh.add_issue(41, "add-widget-tests", "Cover the widget module.")
    fake_gh.add_issue(50, "already-claimed", "Someone else took this.")

    gate = connect_gate(harness, "IssueSelector")
    harness.wait_for_widget(gate, "ticket_btn_41")
    harness.wait_for_widget(gate, "ticket_btn_50")

    dead = next(issue for issue in fake_gh.issues if issue.number == 50)
    dead.labels = ("some-other-label",)
    signal_poll(gate)

    harness.wait_until(
        lambda: not gate.exists("ticket_btn_50"),
        message="an unlabeled ticket to leave the board",
    )
    assert gate.exists("ticket_btn_41")


# --- H2: PR → branch → order ref -------------------------------------------


@on_canvas
def test_merge_resolver_stays_idle_until_the_poll_input(fake_gh, harness) -> None:
    """Cabling git does not fetch. A poll input does."""
    fake_gh.add_merge_fail(12, "stuck", PR_URL, branch=BRANCH)

    gate = harness.drop("MergeResolver")
    attach_git(harness, gate, REPO_URL)
    harness.pump(4)

    assert gate.get("status_text") == "Idle"
    assert not gate.exists("issue_btn_12")
    assert gate.exists("when.in")

    signal_poll(gate)
    harness.wait_for_widget(gate, "issue_btn_12")


@on_canvas
def test_h2_merge_resolver_orders_a_fix_on_the_pull_requests_branch(
    fake_gh, harness, workorders
) -> None:
    """The whole point: the agent has to start on the branch that is stuck."""
    fake_gh.add_merge_fail(12, "stuck", PR_URL, branch=BRANCH)

    gate = connect_gate(harness, "MergeResolver", factory=True)
    press_row(harness, gate, 12)

    entries = workorders()
    assert len(entries) == 1, f"expected one WORK hash, got {entries}"
    _order_id, fields = entries[0]
    assert WORK_CONTRACT_FIELDS <= set(fields)
    assert fields["ref"] == BRANCH
    assert fields["repo_url"] == REPO_URL
    assert "12" in fields["title"]
    assert BRANCH in fields["instructions"]
    assert "dev" in fields["instructions"]


@on_canvas
def test_h2c_the_row_shows_the_branch_rather_than_the_issue_number(
    fake_gh, harness
) -> None:
    fake_gh.add_merge_fail(12, "stuck", PR_URL, branch=BRANCH)

    gate = connect_gate(harness, "MergeResolver")
    harness.wait_for_widget(gate, "issue_btn_12")
    harness.wait_until(
        lambda: BRANCH in gate.label("issue_btn_12"),
        message="the row label to name the branch",
    )


@on_canvas
def test_h2d_a_sent_ticket_leaves_and_stays_off_while_the_fix_is_in_hand(
    fake_gh, harness, workorders
) -> None:
    """A dispatched PR leaves. A later poll (real claims reader) cannot send a second agent."""
    fake_gh.add_merge_fail(12, "stuck", PR_URL, branch=BRANCH)
    fake_gh.add_merge_fail(
        13, "also-stuck", "https://github.com/acme/widgets/pull/13"
    )

    gate = connect_gate(harness, "MergeResolver", factory=True)
    press_row(harness, gate, 12)

    assert len(workorders()) == 1
    assert not gate.exists("issue_btn_12"), "a sent ticket leaves"
    assert not gate.exists("issue_light_12")
    assert gate.enabled("issue_btn_13")
    assert "fixing" in gate.get("status_text")
    assert 12 in harness.live_model(gate)._stale

    # PR 14 marks the moment the next poll has landed.
    fake_gh.add_merge_fail(14, "third", "https://github.com/acme/widgets/pull/14")
    signal_poll(gate, harness)
    harness.wait_for_widget(gate, "issue_btn_14")
    harness.settle()
    assert not gate.exists("issue_btn_12"), "a still-failing PR came back while the fix is in hand"
    assert 12 in harness.live_model(gate)._stale
    assert len(workorders()) == 1


@on_canvas
def test_h2f_switching_repos_does_not_keep_the_previous_fix(
    fake_gh, harness, workorders
) -> None:
    """A fix is for one repo. The same PR number on the next repo stays armed.

    A listing still in flight for the previous URL is dropped:
    ``test_h2f_a_new_repo_drops_the_fix_and_a_late_listing``.
    """
    fake_gh.add_merge_fail(12, "stuck", PR_URL, branch=BRANCH)
    gate = harness.drop("MergeResolver")
    attach_factory(harness, gate)
    git = attach_git(harness, gate, REPO_URL)
    signal_poll(gate)
    press_row(harness, gate, 12)
    assert len(workorders()) == 1
    assert not gate.exists("issue_btn_12")

    other = "https://github.com/acme/other"
    git.type_into("git_url", other)
    model = harness.live_model(gate)
    harness.wait_until(
        lambda: model._current_repo_url == other, message="the board to follow the new repo"
    )
    harness.settle()

    assert 12 not in model._stale, "a fix for the previous repo disarmed the new one"
    assert not gate.exists("issue_btn_12")

    signal_poll(gate)
    harness.wait_for_widget(gate, "issue_btn_12")
    assert gate.enabled("issue_btn_12")
    assert 12 not in model._stale


# --- H2, headless: the fix in hand across polls -----------------------------------


def _ids(host) -> list[str]:
    return [row["id"] for row in host.call("merge", "LIST_TICKETS")]


def _poll(host, seen, count: int) -> None:
    """POLL_REMOTE, then run the loop until the claims reader is called ``count`` times."""
    host.call("merge", "POLL_REMOTE")
    assert host.scheduler.run_until(lambda: len(seen) == count, timeout=WAIT)
    host.scheduler.run_for(0.1)


def _work_hashes(server) -> list[str]:
    return [key for key in server.hashes if key.startswith("WORK:")]


def _sent_board(fake_gh, host, server, claims):
    """Merge Resolver on REPO_URL with PR 12 dispatched and its claim in Redis."""
    table, seen = claims
    model, feed = _merge_board(host)
    server.client().pubsub().subscribe("WORK:factory")
    feed.put("repo", REPO_URL)
    host.start()
    _poll(host, seen, 1)
    assert "12" in _ids(host)
    assert host.call("merge", "SEND_TICKET", {"ticket_id": "12"}) is True
    # The real claims reader finds the WORK hash this model sent.
    table[12] = (CLAIMED, "")
    return model, feed, seen


def _pull(fake_gh, number: int):
    return next(item for item in fake_gh.pull_requests if item.number == number)


def test_h2d_a_fix_in_hand_stays_off_until_github_can_merge_the_pull(
    fake_gh, host, server, claims
) -> None:
    fake_gh.add_merge_fail(12, "stuck", PR_URL, branch=BRANCH)
    fake_gh.add_merge_fail(13, "also-stuck", "https://github.com/acme/widgets/pull/13")
    model, _feed, seen = _sent_board(fake_gh, host, server, claims)

    assert _ids(host) == ["13"], "a sent ticket leaves"
    assert 12 in model._stale
    assert "1 fixing" in state_of(host, "merge")["status"]

    _poll(host, seen, 2)
    assert _ids(host) == ["13"], "a still-failing PR came back while the fix is in hand"
    assert 12 in model._stale
    assert len(_work_hashes(server)) == 1

    _pull(fake_gh, 12).mergeable = True
    _poll(host, seen, 3)
    assert _ids(host) == ["13"], "a PR GitHub can merge again must leave"
    assert 12 not in model._stale


def test_h2e_an_unscored_poll_does_not_revive_a_dispatched_conflict(
    fake_gh, host, server, claims
) -> None:
    """A null ``mergeable`` is GitHub recalculating, not a resolved conflict."""
    fake_gh.add_merge_fail(12, "stuck", PR_URL, branch=BRANCH)
    model, _feed, seen = _sent_board(fake_gh, host, server, claims)
    assert _ids(host) == [], "a sent ticket leaves"
    assert len(_work_hashes(server)) == 1

    pr = _pull(fake_gh, 12)
    pr.mergeable = None
    ok, rows, err, unscored = model._fetch_rows("acme", "widgets")
    assert ok and err is None
    assert rows == []
    assert unscored == [12]
    _poll(host, seen, 2)
    assert 12 in model._stale
    assert _ids(host) == [], "a rescoring PR must stay off the board"

    pr.mergeable = False
    _poll(host, seen, 3)
    assert _ids(host) == [], "a still-failing PR came back after GitHub finished calculating"
    assert 12 in model._stale
    assert len(_work_hashes(server)) == 1

    pr.mergeable = True
    _poll(host, seen, 4)
    assert 12 not in model._stale
    assert _ids(host) == []


def test_h2f_a_new_repo_drops_the_fix_and_a_late_listing(
    fake_gh, host, server, claims
) -> None:
    fake_gh.add_merge_fail(12, "stuck", PR_URL, branch=BRANCH)
    table, _seen = claims
    model, feed, seen = _sent_board(fake_gh, host, server, claims)
    assert 12 in model._stale
    table.clear()  # the order was for the previous repo

    other = "https://github.com/acme/other"
    feed.put("repo", other)
    assert model._current_repo_url == other
    assert 12 not in model._stale, "a fix for the previous repo disarmed the new one"
    # A listing still in flight for the previous URL must not paint this board.
    model._apply(("sync", [GateRow(12, "stuck", PR_URL, BRANCH, "dev")], [], REPO_URL))
    assert _ids(host) == []
    assert 12 not in model._stale

    _poll(host, seen, 2)
    assert _ids(host) == ["12"]
    assert host.call("merge", "LIST_TICKETS")[0]["fixing"] == ""


# --- H3: a PR with no head branch is not dispatchable ----------------------


@on_canvas
def test_h3_a_pull_request_without_a_branch_is_not_dispatchable(
    fake_gh, harness, workorders
) -> None:
    fake_gh.add_pull_request(
        12, head="", url=PR_URL, title="stuck", mergeable=False
    )

    gate = connect_gate(harness, "MergeResolver")
    harness.wait_for_widget(gate, "issue_btn_12")
    harness.pump(3)

    assert not gate.enabled("issue_btn_12")
    assert workorders() == []


# --- H4: success and failure are opposite queues ---------------------------


@on_canvas
def test_h4_a_mergeable_pr_is_not_on_merge_resolver(fake_gh, harness) -> None:
    fake_gh.add_merge_success(12, "clean", PR_URL, branch=BRANCH)
    fake_gh.add_merge_fail(13, "stuck", "https://github.com/acme/widgets/pull/13")

    gate = connect_gate(harness, "MergeResolver")
    harness.wait_for_widget(gate, "issue_btn_13")
    assert not gate.exists("issue_btn_12")


def test_h4b_list_merge_prs_splits_success_and_failure() -> None:
    from samdesk_contracts.human_gate import (
        MERGE_CHECK_FAILURE,
        MERGE_CHECK_SUCCESS,
        list_merge_prs,
    )
    from samdesk_canvas.testing import FakeGh

    gh = FakeGh()
    gh.add_merge_success(12, "clean", PR_URL, branch=BRANCH)
    gh.add_merge_fail(13, "stuck", "https://github.com/acme/widgets/pull/13")

    ok, success, err = list_merge_prs(
        "acme", "widgets", MERGE_CHECK_SUCCESS, api=gh
    )
    assert ok and not err
    assert [pr.number for pr in success] == [12]
    assert success[0].branch == BRANCH

    ok, failed, err = list_merge_prs(
        "acme", "widgets", MERGE_CHECK_FAILURE, api=gh
    )
    assert ok and not err
    assert [pr.number for pr in failed] == [13]


@on_canvas
def test_h4c_native_mergeable_failure_reaches_merge_resolver(
    fake_gh, harness
) -> None:
    fake_gh.add_pull_request(
        12, title="stuck", url=PR_URL, head=BRANCH, mergeable=False
    )
    fake_gh.add_pull_request(
        13,
        title="clean",
        url="https://github.com/acme/widgets/pull/13",
        mergeable=True,
    )

    gate = connect_gate(harness, "MergeResolver")
    harness.wait_for_widget(gate, "issue_btn_12")
    assert not gate.exists("issue_btn_13")


# --- H5: no TARGET cable leaves ref empty -----------------------------------


@on_canvas
def test_h5_issue_selector_leaves_ref_empty_without_a_target(
    fake_gh, harness, workorders
) -> None:
    """No TARGET cable: ``ref`` stays empty so the factory picks the base branch.

    GitHub's default branch on this repo is ``trunk``. That name must not
    land on the order.
    """
    from samdesk_contracts.wire.work import cloud_order_from_work

    fake_gh.default_branch = "trunk"
    fake_gh.add_issue(41, "add-widget-tests", "Cover the widget module.")

    gate = connect_gate(harness, "IssueSelector", factory=True)
    harness.wait_for_widget(gate, "ticket_btn_41")
    gate.click("ticket_btn_41")
    harness.settle()

    entries = workorders()
    assert len(entries) == 1
    fields = entries[0][1]
    assert fields.get("ref", "") == ""
    assert cloud_order_from_work(fields)["ref"] == ""
