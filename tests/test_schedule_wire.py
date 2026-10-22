"""Scheduler wire: after tokens, job hashes, and settlement lookup."""

from __future__ import annotations

from samdesk_contracts.wire import cloud, schedule, work


def test_parse_after_reads_depends_on_and_plain_after() -> None:
    assert schedule.parse_after("Depends-on: #12\nDo the rest.") == "12"
    assert schedule.parse_after("After: abcdef12") == "abcdef12"
    assert schedule.parse_after("Blocked by #9") == "9"
    assert schedule.parse_after("no predecessor here") == ""
    assert schedule.parse_after("", "Depends on 4") == "4"


def test_job_fields_keep_issue_and_after() -> None:
    fields = schedule.job_fields(
        order_id="order-1",
        title="second",
        issue="#12",
        after="#9",
        status=schedule.STATUS_BLOCKED,
        sink_id="sched",
    )
    assert fields["issue"] == "12"
    assert fields["after"] == "9"
    assert schedule.parse_job(fields)["status"] == schedule.STATUS_BLOCKED


def test_parse_mode_defaults_to_serial() -> None:
    assert schedule.parse_mode("parallel") == schedule.MODE_PARALLEL
    assert schedule.parse_mode("nope") == schedule.MODE_SERIAL


def test_targets_round_trip() -> None:
    raw = schedule.targets_json(["factory-a", "", "factory-a", "factory-b"])
    assert schedule.parse_targets(raw) == ["factory-a", "factory-b"]
    assert schedule.parse_targets("") == []


def test_settled_for_reads_cloudsettled(redis_client) -> None:
    cloud.publish_finished(
        redis_client,
        cloud.cloudfinished_fields(
            order_id="out-1",
            status=cloud.STATUS_FINISHED,
            agent_id="bc-1",
            pr_url="https://github.com/acme/widgets/pull/7",
        ),
        stream=False,
    )
    found = schedule.settled_for(redis_client, order_id="out-1")
    assert found is not None
    assert found["pr_url"].endswith("/pull/7")
    assert schedule.settled_for(redis_client, order_id="missing") is None


def test_settled_for_reads_a_handed_off_run(redis_client) -> None:
    redis_client.hset(
        cloud.cloudrun_key("bc-2"),
        mapping=cloud.cloudrun_fields(
            order_id="out-2",
            repo_url="https://github.com/acme/widgets",
            title="first",
            status=cloud.STATUS_RUNNING,
            pr_url="https://github.com/acme/widgets/pull/8",
            issue="4",
        ),
    )
    found = schedule.settled_for(redis_client, issue="4")
    assert found is not None
    assert found["order_id"] == "out-2"


def test_work_hash_keeps_after() -> None:
    fields = work.stringify_work(
        {
            "order_id": "order-1",
            "repo_url": "https://github.com/acme/widgets",
            "title": "second",
            "instructions": "Depends-on: #1\nDo the rest.",
            "after": "1",
        }
    )
    assert fields["after"] == "1"
