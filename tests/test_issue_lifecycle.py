"""Issue labels follow the factory, not the dispatcher click.

``FakeGh`` stands in for GitHub and ``FakeCloudFactory`` for the VM. The
assertions are the transitions a person cannot see from the canvas: a launch
that never starts, a pull request that does, a reject, and a label left behind
when the process died.
"""

from __future__ import annotations

import pytest
from conftest import TEST_SINK_ID
from megadesk_contracts.testing import FakeGh
from megadesk_contracts.wire import cloud as wire
from megadesk_contracts.wire import work as work_wire

pytestmark = pytest.mark.redis

REPO_URL = "https://github.com/acme/widgets"
INSTRUCTIONS = "Explain the reset."
TITLE = "Document the reset"


def place_order(redis_client, *, issue: str, order_id: str = "") -> str:
    order_id = order_id or wire.new_order_id()
    work_wire.dispatch_work(
        redis_client,
        TEST_SINK_ID,
        {
            "order_id": order_id,
            "repo_url": REPO_URL,
            "title": TITLE,
            "instructions": INSTRUCTIONS,
            "auto_pr": True,
            "issue": issue,
        },
    )
    return order_id


def labels_of(gh: FakeGh, number: int) -> tuple[str, ...]:
    return next(issue.labels for issue in gh.issues if issue.number == number)


def test_a_startup_failure_ends_at_agent_failed_with_one_comment(
    cloud_factory, fake_cloud_factory, redis_client
) -> None:
    gh = FakeGh()
    gh.add_issue(41, TITLE, INSTRUCTIONS)
    cloud_factory.github = gh
    fake_cloud_factory.startup_error = "no CURSOR_API_KEY in the environment"
    place_order(redis_client, issue="41")

    assert cloud_factory.poll_orders() == 0

    assert labels_of(gh, 41) == ("agent-failed",)
    assert gh.comments[41] == [
        "agent-failed: could not start: no CURSOR_API_KEY in the environment"
    ]
    assert "bc-" not in gh.comments[41][0]


def test_a_run_error_ends_at_agent_failed(
    cloud_factory, fake_cloud_factory, redis_client
) -> None:
    gh = FakeGh()
    gh.add_issue(41, TITLE, INSTRUCTIONS)
    cloud_factory.github = gh
    fake_cloud_factory.run_error = "the agent could not find the file"
    fake_cloud_factory.polls_before_finish = 0
    place_order(redis_client, issue="41")

    assert cloud_factory.poll_orders() == 1
    assert cloud_factory.poll_runs(force=True) == 1

    assert "agent-failed" in labels_of(gh, 41)
    assert "in-progress" not in labels_of(gh, 41)
    assert len(gh.comments[41]) == 1
    assert "run failed" in gh.comments[41][0]
    assert "bc-" not in gh.comments[41][0]


def test_a_pull_request_moves_the_issue_to_in_review_and_links_it(
    cloud_factory, fake_cloud_factory, redis_client
) -> None:
    gh = FakeGh()
    gh.add_issue(41, TITLE, INSTRUCTIONS)
    gh.add_pull_request(1, body="Shipped the reset.")
    cloud_factory.github = gh
    place_order(redis_client, issue="41")

    assert cloud_factory.poll_orders() == 1
    assert "in-progress" in labels_of(gh, 41)
    assert "Closes #41" in fake_cloud_factory.launches[0]["instructions"]

    assert cloud_factory.poll_runs(force=True) == 0
    assert cloud_factory.poll_runs(force=True) == 1

    assert "in-review" in labels_of(gh, 41)
    assert "in-progress" not in labels_of(gh, 41)
    assert "agent-ready" not in labels_of(gh, 41)
    assert gh.pull_requests[0].body.count("Closes #41") == 1
    assert "Shipped the reset." in gh.pull_requests[0].body
    assert gh.comments.get(41, []) == []


def test_a_reject_returns_the_issue_to_agent_ready(
    cloud_factory, fake_cloud_factory, redis_client
) -> None:
    gh = FakeGh()
    gh.add_issue(41, TITLE, INSTRUCTIONS)
    cloud_factory.github = gh
    order_id = place_order(redis_client, issue="41")

    assert cloud_factory.poll_orders() == 1
    assert "in-progress" in labels_of(gh, 41)

    assert cloud_factory.reject(order_id) is True

    assert "agent-ready" in labels_of(gh, 41)
    assert "in-progress" not in labels_of(gh, 41)
    assert "dispatched" not in labels_of(gh, 41)
    assert gh.comments.get(41, []) == []


def test_a_pull_request_number_is_not_relabeled(
    cloud_factory, fake_cloud_factory, redis_client
) -> None:
    """AutoIntegrate stores a pull number in the same field as a ticket."""
    gh = FakeGh()
    gh.add_pull_request(12, title="stuck")
    cloud_factory.github = gh
    fake_cloud_factory.startup_error = "no CURSOR_API_KEY in the environment"
    place_order(redis_client, issue="12")

    assert cloud_factory.poll_orders() == 0

    assert not any(
        "/issues/12/labels" in path for _method, path, _query, _body in gh.calls
    )
    assert gh.pull_requests[0].body == ""


def test_sweep_resets_an_untracked_issue_and_keeps_a_live_one(
    cloud_factory, redis_client
) -> None:
    gh = FakeGh()
    gh.add_issue(7, "stale", labels=("in-progress",))
    gh.add_issue(8, "live", labels=("in-progress",))
    gh.add_issue(3, "waiting", labels=("dispatched",))
    gh.add_issue(11, "has-pr", labels=("in-progress",))
    gh.add_pull_request(20, title="the work", body="Closes #11")
    cloud_factory.github = gh
    redis_client.hset(
        wire.cloudrun_key("bc-live"),
        mapping=wire.cloudrun_fields(
            order_id="ord-live",
            repo_url=REPO_URL,
            title="live",
            status=wire.STATUS_RUNNING,
            issue="8",
            repo="acme/widgets",
        ),
    )
    cloud_factory._pending.append(
        ("WORK:abc", {"issue": "3", "repo_url": REPO_URL, "order_id": "abc"})
    )

    assert cloud_factory.sweep_stale_issues(force=True) == 1

    assert "agent-failed" in labels_of(gh, 7)
    assert gh.comments[7] == ["agent-failed: lost track of run"]
    assert labels_of(gh, 8) == ("in-progress",)
    assert labels_of(gh, 3) == ("dispatched",)
    assert labels_of(gh, 11) == ("in-progress",)
    assert 8 not in gh.comments
    assert 11 not in gh.comments

    assert cloud_factory.sweep_stale_issues(force=True) == 0
    assert len(gh.comments[7]) == 1


def test_sweep_is_throttled_to_about_a_minute(cloud_factory, redis_client) -> None:
    gh = FakeGh()
    gh.add_issue(7, "stale", labels=("in-progress",))
    cloud_factory.github = gh
    redis_client.hset(
        wire.cloudrun_key("bc-other"),
        mapping=wire.cloudrun_fields(
            order_id="ord-other",
            repo_url=REPO_URL,
            title="other",
            status=wire.STATUS_RUNNING,
            issue="1",
            repo="acme/widgets",
        ),
    )

    assert cloud_factory.sweep_stale_issues() == 1
    gh.add_issue(8, "later", labels=("in-progress",))
    assert cloud_factory.sweep_stale_issues() == 0
    assert labels_of(gh, 8) == ("in-progress",)
    assert cloud_factory.sweep_stale_issues(force=True) == 1
    assert "agent-failed" in labels_of(gh, 8)


def test_sweep_keeps_a_remote_run_and_ignores_another_repos_number(
    cloud_factory, redis_client
) -> None:
    from megadesk_contracts.wire import remote as remote_wire

    gh = FakeGh()
    gh.add_issue(8, "on a laptop", labels=("in-progress",))
    gh.add_issue(7, "same number elsewhere", labels=("in-progress",))
    cloud_factory.github = gh
    redis_client.hset(
        remote_wire.remoterun_key("bc-remote"),
        mapping=remote_wire.remoterun_fields(
            order_id="ord-remote",
            repo_url=REPO_URL,
            title="on a laptop",
            status=remote_wire.STATUS_RUNNING,
            machine="laptop",
            issue="8",
            repo="acme/widgets",
        ),
    )
    other = {
        "issue": "7",
        "repo": "other/lib",
        "repo_url": "https://github.com/other/lib",
        "status": wire.STATUS_RUNNING,
        "pr_url": "",
    }
    assert cloud_factory._issue_is_accounted_for(
        "acme", "widgets", 7, [("bc-other", other)], set(), set(), set()
    ) is False
    assert cloud_factory._issue_is_accounted_for(
        "other", "lib", 7, [("bc-other", other)], set(), set(), set()
    ) is True

    assert cloud_factory.sweep_stale_issues(force=True) == 1
    assert labels_of(gh, 8) == ("in-progress",)
    assert "agent-failed" in labels_of(gh, 7)
    assert 8 not in gh.comments


def test_a_fresh_issue_claim_holds_the_ticket_until_it_expires(
    cloud_factory, redis_client
) -> None:
    import time

    from megadesk_contracts.wire import work as work_wire

    gh = FakeGh()
    gh.add_issue(7, "launching", labels=("dispatched",))
    cloud_factory.github = gh
    redis_client.hset(
        work_wire.work_key("ord-hold"),
        mapping={
            "order_id": "ord-hold",
            "repo_url": REPO_URL,
            "title": "launching",
            "instructions": "hold",
            "issue": "7",
            "sink_id": "other-factory",
            "issue_claim": str(time.time() + 300),
        },
    )

    assert cloud_factory.sweep_stale_issues(force=True) == 0
    assert labels_of(gh, 7) == ("dispatched",)

    redis_client.hset(work_wire.work_key("ord-hold"), "issue_claim", "1")
    assert cloud_factory.sweep_stale_issues(force=True) == 1
    assert "agent-failed" in labels_of(gh, 7)


def test_a_pull_in_another_repo_is_not_linked(cloud_factory) -> None:
    gh = FakeGh()
    gh.add_issue(41, TITLE, INSTRUCTIONS)
    gh.add_pull_request(3, body="Did the work.", url="https://github.com/other/lib/pull/3")
    cloud_factory.github = gh
    cloud_factory._link_pull_request(
        {"issue": "41", "repo": "acme/widgets", "repo_url": REPO_URL},
        "https://github.com/other/lib/pull/3",
    )
    assert gh.pull_requests[0].body == "Did the work."
