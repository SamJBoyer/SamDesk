"""Scheduler holds WORK and releases it onto a factory sink."""

from __future__ import annotations

import pytest
from samdesk_contracts.wire import cloud, schedule, work
from test_cloudfactory_flow import INSTRUCTIONS, REPO_URL, TITLE, place_order

SINK = "sched-sink"
FACTORY = "factory-sink"

pytestmark = pytest.mark.redis


@pytest.fixture
def scheduler(redis_client):
    from SchedulerManager.manager import SchedulerManager

    manager = SchedulerManager(
        redis=redis_client,
        sink_id=SINK,
        poll_interval=0.0,
        retry_delay=0.0,
    )
    manager.set_mode(schedule.MODE_SERIAL)
    manager.set_targets([FACTORY])
    manager.ensure_listen()
    yield manager
    if manager._inbox is not None:
        manager._inbox.close()
        manager._inbox = None


def _place(
    redis_client,
    *,
    title: str = TITLE,
    issue: str = "",
    after: str = "",
    instructions: str = INSTRUCTIONS,
) -> str:
    contract = {
        "repo_url": REPO_URL,
        "title": title,
        "instructions": instructions,
        "auto_pr": True,
    }
    if issue:
        contract["issue"] = issue
    if after:
        contract["after"] = after
    return work.dispatch_work(redis_client, SINK, contract)


def _factory_orders(redis_client) -> list[dict[str, str]]:
    return [
        fields
        for fields in work.list_work(redis_client, sink_id=FACTORY)
        if str(fields.get("sink_id") or "") == FACTORY
    ]


def _handoff(redis_client, order_id: str) -> None:
    cloud.publish_finished(
        redis_client,
        cloud.cloudfinished_fields(
            order_id=order_id,
            status=cloud.STATUS_FINISHED,
            agent_id="bc-sched",
            pr_url="https://github.com/acme/widgets/pull/3",
        ),
        stream=False,
    )


def test_serial_holds_the_second_job_until_the_first_settles(
    scheduler, redis_client
) -> None:
    first = _place(redis_client, title="first", issue="1")
    second = _place(redis_client, title="second", issue="2")

    assert scheduler.poll_once() == 1
    outbound = _factory_orders(redis_client)
    assert len(outbound) == 1
    assert outbound[0]["title"] == "first"
    jobs = {job["order_id"]: job for job in scheduler.list_jobs()}
    assert jobs[first]["status"] == schedule.STATUS_RUNNING
    assert jobs[second]["status"] == schedule.STATUS_WAITING

    assert scheduler.poll_once() == 0
    assert len(_factory_orders(redis_client)) == 1

    _handoff(redis_client, outbound[0]["order_id"])
    assert scheduler.poll_once() == 1
    released = _factory_orders(redis_client)
    assert len(released) == 2
    assert {row["title"] for row in released} == {"first", "second"}
    jobs = {job["order_id"]: job for job in scheduler.list_jobs()}
    assert jobs[first]["status"] == schedule.STATUS_DONE
    assert jobs[second]["status"] == schedule.STATUS_RUNNING


def test_parallel_forwards_both_jobs(scheduler, redis_client) -> None:
    scheduler.set_mode(schedule.MODE_PARALLEL)
    _place(redis_client, title="one", issue="1")
    _place(redis_client, title="two", issue="2")

    assert scheduler.poll_once() == 2
    assert {row["title"] for row in _factory_orders(redis_client)} == {"one", "two"}


def test_after_blocks_until_the_predecessor_settles(scheduler, redis_client) -> None:
    scheduler.set_mode(schedule.MODE_PARALLEL)
    first = _place(redis_client, title="setup", issue="10")
    second = _place(
        redis_client,
        title="follow",
        issue="11",
        after="10",
        instructions="Depends-on: #10\nThen follow.",
    )

    assert scheduler.poll_once() == 1
    jobs = {job["order_id"]: job for job in scheduler.list_jobs()}
    assert jobs[first]["status"] == schedule.STATUS_RUNNING
    assert jobs[second]["status"] == schedule.STATUS_BLOCKED
    assert jobs[second]["after"] == "10"
    assert len(_factory_orders(redis_client)) == 1

    _handoff(redis_client, jobs[first]["outbound_id"])
    assert scheduler.poll_once() == 1
    jobs = {job["order_id"]: job for job in scheduler.list_jobs()}
    assert jobs[first]["status"] == schedule.STATUS_DONE
    assert jobs[second]["status"] == schedule.STATUS_RUNNING


def test_after_is_read_from_the_issue_body(scheduler, redis_client) -> None:
    scheduler.set_mode(schedule.MODE_PARALLEL)
    _place(redis_client, title="setup", issue="4")
    _place(
        redis_client,
        title="follow",
        issue="5",
        instructions="Blocked by #4\nDo the rest.",
    )
    scheduler.poll_once()
    jobs = {job["title"]: job for job in scheduler.list_jobs()}
    assert jobs["follow"]["after"] == "4"
    assert jobs["follow"]["status"] == schedule.STATUS_BLOCKED


def test_force_release_skips_the_wait(scheduler, redis_client) -> None:
    first = _place(redis_client, title="first", issue="1")
    second = _place(redis_client, title="second", issue="2")
    scheduler.poll_once()
    assert scheduler.force_release(second) is True
    assert scheduler.poll_once() == 1
    jobs = {job["order_id"]: job for job in scheduler.list_jobs()}
    assert jobs[first]["status"] == schedule.STATUS_RUNNING
    assert jobs[second]["status"] == schedule.STATUS_RUNNING
    assert len(_factory_orders(redis_client)) == 2


def test_remove_drops_a_waiting_job(scheduler, redis_client) -> None:
    _place(redis_client, title="first", issue="1")
    second = _place(redis_client, title="second", issue="2")
    scheduler.poll_once()
    assert scheduler.remove_job(second) is True
    titles = {job["title"] for job in scheduler.list_jobs()}
    assert titles == {"first"}
    assert scheduler.remove_job(second) is False


def test_a_restart_keeps_arrival_order(redis_client) -> None:
    from SchedulerManager.manager import SchedulerManager

    early = SchedulerManager(redis=redis_client, sink_id=SINK, poll_interval=0.0)
    early.set_mode(schedule.MODE_SERIAL)
    early.set_targets([FACTORY])
    early.ensure_listen()
    first = _place(redis_client, title="first", issue="1")
    second = _place(redis_client, title="second", issue="2")
    early.poll_once()
    outbound = _factory_orders(redis_client)
    assert len(outbound) == 1
    assert outbound[0]["title"] == "first"

    later = SchedulerManager(redis=redis_client, sink_id=SINK, poll_interval=0.0)
    later.set_targets([FACTORY])
    later.ensure_listen()
    later.poll_once()
    jobs = {job["order_id"]: job for job in later.list_jobs()}
    assert jobs[first]["status"] == schedule.STATUS_RUNNING
    assert jobs[second]["status"] == schedule.STATUS_WAITING
    assert len(_factory_orders(redis_client)) == 1

    _handoff(redis_client, outbound[0]["order_id"])
    assert later.poll_once() == 1
    assert len(_factory_orders(redis_client)) == 2
    if early._inbox is not None:
        early._inbox.close()
    if later._inbox is not None:
        later._inbox.close()


def test_jobs_published_while_down_keep_issue_order(redis_client) -> None:
    """Hashes that arrived before listen still serialize; SCAN order is ignored."""
    from SchedulerManager.manager import SchedulerManager

    first = _place(redis_client, title="first", issue="1")
    second = _place(redis_client, title="second", issue="2")
    manager = SchedulerManager(redis=redis_client, sink_id=SINK, poll_interval=0.0)
    manager.set_mode(schedule.MODE_SERIAL)
    manager.set_targets([FACTORY])
    manager.ensure_listen()
    assert manager.poll_once() == 1
    outbound = _factory_orders(redis_client)
    assert len(outbound) == 1
    assert outbound[0]["title"] == "first"
    jobs = {job["order_id"]: job for job in manager.list_jobs()}
    assert jobs[first]["status"] == schedule.STATUS_RUNNING
    assert jobs[second]["status"] == schedule.STATUS_WAITING
    if manager._inbox is not None:
        manager._inbox.close()


def test_no_factory_cable_holds_the_job(scheduler, redis_client) -> None:
    scheduler.set_targets([])
    _place(redis_client, title="held")
    assert scheduler.poll_once() == 0
    assert _factory_orders(redis_client) == []
    jobs = scheduler.list_jobs()
    assert len(jobs) == 1
    assert jobs[0]["status"] == schedule.STATUS_WAITING


def test_place_order_helper_still_reaches_a_direct_factory(redis_client) -> None:
    """The existing factory path is unchanged: WORK can skip the scheduler."""
    order_id = place_order(redis_client, sink_id=FACTORY, issue="9")
    assert work.load_work(redis_client, work.work_key(order_id))["sink_id"] == FACTORY
