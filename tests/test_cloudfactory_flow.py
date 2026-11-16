"""CursorCloudFactory end to end, without spending money or opening a real PR.

``FakeCloudFactory`` stands in for Cursor's VM; everything either side of it is
real — the WORK hash + sink PUBLISH, the run registry, failure CLOUDFINISHED
payloads, and the canvas widgets that list queued orders and live agents.

The assertions cluster around one risk. Every other failure here is cosmetic, but
launching twice for one order means two pull requests, so duplicate suppression
and the retry rules get tested harder than the rest.
"""

from __future__ import annotations

from typing import Any

import pytest
from conftest import (
    CLOUDFINISHED_CANONICAL_FIELDS,
    CLOUDRUN_CANONICAL_FIELDS,
    TEST_SINK_ID,
    WORK_CONTRACT_FIELDS,
    attach_factory,
    attach_git,
    signal_poll,
    wait_delivered,
)
from samdesk_contracts import AgentRunError, AgentStartupError, RunHandle, RunStatus
from samdesk_contracts.wire import cloud as wire
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.signal import publish_fields

pytestmark = pytest.mark.redis

REPO_URL = "https://github.com/acme/widgets"
INSTRUCTIONS = "Explain in the README why the frame pump needs a reset."
TITLE = "Document the frame pump reset"


def _remote_has(monkeypatch: pytest.MonkeyPatch, *heads: str) -> None:
    """Keep launch-option tests off the network. Empty ``ref`` still resolves."""
    found = frozenset(heads)
    monkeypatch.setattr(
        "CloudFactoryManager.runtime.fetch_remote_head_names",
        lambda repo_url, found=found: set(found),
    )


def _refuse_branch_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """A disconnected repo must fail before ``git ls-remote``."""

    def _boom(repo_url: str) -> set[str]:
        raise AssertionError(
            f"branch lookup ran before the Cursor repo check ({repo_url})"
        )

    monkeypatch.setattr(
        "CloudFactoryManager.runtime.fetch_remote_head_names",
        _boom,
    )


# --- helpers ---------------------------------------------------------------


def place_order(
    redis_client,
    *,
    order_id: str = "",
    repo_url: str = REPO_URL,
    title: str = TITLE,
    instructions: str = INSTRUCTIONS,
    auto_pr: bool = True,
    sink_id: str = TEST_SINK_ID,
    ref: str = "",
    issue: str = "",
) -> str:
    order_id = order_id or wire.new_order_id()
    contract: dict[str, Any] = {
        "order_id": order_id,
        "repo_url": repo_url,
        "title": title,
        "instructions": instructions,
        "auto_pr": auto_pr,
    }
    if ref:
        contract["ref"] = ref
    if issue:
        contract["issue"] = issue
    work_wire.dispatch_work(redis_client, sink_id, contract)
    return order_id


def store_order(
    redis_client,
    *,
    order_id: str = "",
    repo_url: str = REPO_URL,
    title: str = TITLE,
    instructions: str = INSTRUCTIONS,
    auto_pr: bool = True,
) -> str:
    """Seed a WORK hash without signalling execution."""
    order_id = order_id or wire.new_order_id()
    fields = work_wire.stringify_work(
        {
            "order_id": order_id,
            "repo_url": repo_url,
            "title": title,
            "instructions": instructions,
            "auto_pr": auto_pr,
        }
    )
    redis_client.hset(work_wire.work_key(order_id), mapping=fields)
    return order_id


def seed_run(
    redis_client,
    *,
    agent_id: str = "bc-seeded01",
    status: str = wire.STATUS_RUNNING,
    pr_url: str = "",
    title: str = TITLE,
    order_id: str = "",
    run_id: str = "",
) -> str:
    redis_client.hset(
        wire.cloudrun_key(agent_id),
        mapping=wire.cloudrun_fields(
            order_id=order_id or wire.new_order_id(),
            repo_url=REPO_URL,
            title=title,
            status=status,
            pr_url=pr_url,
            run_id=run_id,
        ),
    )
    return agent_id


def runs_on(redis_client) -> dict[str, dict[str, str]]:
    return {
        wire.agent_id_from_key(key): redis_client.hgetall(key)
        for key in redis_client.scan_iter(match=f"{wire.CLOUDRUN_PREFIX}*")
    }


def finished(read_stream) -> list[dict[str, str]]:
    return [fields for _entry_id, fields in read_stream(wire.CLOUDFINISHED_STREAM)]


def _rgb(fill) -> tuple[int, int, int]:
    values = tuple(fill or ())
    if len(values) < 3:
        return (0, 0, 0)
    scale = 255 if max(values[:3]) <= 1 else 1
    return tuple(int(round(channel * scale)) for channel in values[:3])


def pending_orders(CursorCloudFactory) -> int:
    return CursorCloudFactory.pending_count


# --- launching -------------------------------------------------------------


def test_an_order_launches_one_agent_and_registers_it(
    CursorCloudFactory, fake_cloud_factory, redis_client, read_stream
) -> None:
    order_id = place_order(redis_client)

    assert CursorCloudFactory.poll_orders() == 1

    assert len(fake_cloud_factory.launches) == 1
    launch = fake_cloud_factory.launches[0]
    assert launch["repo_url"] == REPO_URL
    assert launch["auto_pr"] is True
    assert INSTRUCTIONS in launch["instructions"]

    registered = runs_on(redis_client)
    assert list(registered) == [launch["agent_id"]]
    fields = registered[launch["agent_id"]]
    assert set(fields) == set(CLOUDRUN_CANONICAL_FIELDS)
    assert fields["order_id"] == order_id
    assert fields["status"] == wire.STATUS_RUNNING
    assert fields["pr_url"] == ""
    assert finished(read_stream) == [], "a launched run has not finished"
    assert pending_orders(CursorCloudFactory) == 0, "a handled order must not stay pending"


def test_the_same_order_twice_still_launches_once(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    """Two launches for one order means two pull requests for one request."""
    order_id = place_order(redis_client)
    CursorCloudFactory.poll_orders()
    place_order(redis_client, order_id=order_id)
    CursorCloudFactory.poll_orders()

    assert len(fake_cloud_factory.launches) == 1
    assert len(runs_on(redis_client)) == 1


def test_an_unusable_order_is_stored_rather_than_retried_forever(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    publish_fields(
        redis_client, work_wire.work_channel(TEST_SINK_ID), {"key": "WORK:missing"}
    )

    assert CursorCloudFactory.poll_orders() == 0
    assert fake_cloud_factory.launches == []
    assert pending_orders(CursorCloudFactory) == 0


def test_a_resubscribe_still_receives_new_orders(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    CursorCloudFactory.ensure_listen()
    assert CursorCloudFactory._inbox is not None
    CursorCloudFactory._inbox.close()
    CursorCloudFactory._inbox = None
    CursorCloudFactory.ensure_listen()
    place_order(redis_client)

    assert CursorCloudFactory.poll_orders() == 1
    assert len(fake_cloud_factory.launches) == 1


def test_a_stale_stream_entry_does_not_launch_an_agent(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    store_order(redis_client)

    assert CursorCloudFactory.poll_orders() == 0
    assert fake_cloud_factory.launches == []


# --- the two failure modes -------------------------------------------------


def test_a_launch_that_never_started_is_reported_with_no_agent(
    CursorCloudFactory, fake_cloud_factory, redis_client, read_stream
) -> None:
    """No agent id exists, so the report cannot carry one — and must not invent one."""
    fake_cloud_factory.startup_error = "no CURSOR_API_KEY in the environment"
    order_id = place_order(redis_client)

    assert CursorCloudFactory.poll_orders() == 0

    reports = finished(read_stream)
    assert len(reports) == 1
    assert set(reports[0]) == set(CLOUDFINISHED_CANONICAL_FIELDS)
    assert reports[0]["status"] == wire.STATUS_STARTUP_ERROR
    assert reports[0]["order_id"] == order_id
    assert reports[0]["agent_id"] == ""
    assert runs_on(redis_client) == {}
    assert pending_orders(CursorCloudFactory) == 0


def test_a_retryable_failure_is_retried_and_still_launches_only_once(
    CursorCloudFactory, fake_cloud_factory, redis_client, read_stream
) -> None:
    """Cursor's own advice decides this; a blind retry could double-launch."""
    fake_cloud_factory.startup_error = "rate limited"
    fake_cloud_factory.retryable = True
    place_order(redis_client)

    assert CursorCloudFactory.poll_orders() == 0
    assert finished(read_stream) == [], "a retryable failure is not an outcome yet"
    assert pending_orders(CursorCloudFactory) == 1, "the order must stay claimed to be retried"

    fake_cloud_factory.startup_error = ""
    assert CursorCloudFactory.poll_orders() == 1

    assert len(fake_cloud_factory.launches) == 1
    assert len(runs_on(redis_client)) == 1


def test_a_retryable_failure_gives_up_and_reports(
    CursorCloudFactory, fake_cloud_factory, redis_client, read_stream
) -> None:
    fake_cloud_factory.startup_error = "rate limited"
    fake_cloud_factory.retryable = True
    place_order(redis_client)

    for _attempt in range(4):
        CursorCloudFactory.poll_orders()

    reports = finished(read_stream)
    assert len(reports) == 1, "one order produces one outcome, however many attempts"
    assert reports[0]["status"] == wire.STATUS_STARTUP_ERROR
    assert pending_orders(CursorCloudFactory) == 0


def test_a_cancel_during_retry_backoff_drops_the_order(
    CursorCloudFactory, fake_cloud_factory, redis_client, read_stream
) -> None:
    """The queue button only writes CLOUDFINISHED. The retry must let go."""
    fake_cloud_factory.startup_error = "rate limited"
    fake_cloud_factory.retryable = True
    order_id = place_order(redis_client)

    assert CursorCloudFactory.poll_orders() == 0
    assert pending_orders(CursorCloudFactory) == 1
    assert finished(read_stream) == []

    redis_client.xadd(
        wire.CLOUDFINISHED_STREAM,
        wire.cloudfinished_fields(
            order_id=order_id, status=wire.STATUS_CANCELLED
        ),
    )
    fake_cloud_factory.startup_error = ""
    assert CursorCloudFactory.poll_orders() == 0
    assert fake_cloud_factory.launches == []
    assert pending_orders(CursorCloudFactory) == 0

    assert CursorCloudFactory.poll_orders() == 0
    assert fake_cloud_factory.launches == []
    assert runs_on(redis_client) == {}
    assert [item["status"] for item in finished(read_stream)] == [wire.STATUS_CANCELLED]


def test_a_cancel_while_the_id_is_minted_drops_the_agent_and_the_retry(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    """Refuse during Cursor's mint: cancel that agent, do not register or retry it."""
    fake_cloud_factory.startup_error = "rate limited"
    fake_cloud_factory.retryable = True
    order_id = place_order(redis_client)
    assert CursorCloudFactory.poll_orders() == 0

    CursorCloudFactory._blocked_until[order_id] = 0.0
    real_launch = fake_cloud_factory.launch

    def launch(order):
        redis_client.xadd(
            wire.CLOUDFINISHED_STREAM,
            wire.cloudfinished_fields(
                order_id=order["order_id"], status=wire.STATUS_CANCELLED
            ),
        )
        fake_cloud_factory.startup_error = ""
        return real_launch(order)

    fake_cloud_factory.launch = launch
    assert CursorCloudFactory.poll_orders() == 0
    assert len(fake_cloud_factory.launches) == 1
    agent_id = fake_cloud_factory.launches[0]["agent_id"]
    assert fake_cloud_factory.cancelled == [agent_id]
    assert runs_on(redis_client) == {}
    assert pending_orders(CursorCloudFactory) == 0

    assert CursorCloudFactory.poll_orders() == 0
    assert len(fake_cloud_factory.launches) == 1


def test_a_run_that_ran_and_failed_is_not_a_startup_error(
    CursorCloudFactory, fake_cloud_factory, redis_client, read_stream
) -> None:
    """Different fix, different retry advice: the transcript is what to look at."""
    fake_cloud_factory.run_error = "the agent could not find the file"
    fake_cloud_factory.polls_before_finish = 0
    place_order(redis_client)
    CursorCloudFactory.poll_orders()

    assert CursorCloudFactory.poll_runs() == 1

    reports = finished(read_stream)
    assert len(reports) == 1
    assert reports[0]["status"] == wire.STATUS_ERROR
    assert reports[0]["agent_id"].startswith(wire.CLOUD_AGENT_ID_PREFIX)
    assert reports[0]["pr_url"] == ""
    agent_id = reports[0]["agent_id"]
    assert agent_id not in runs_on(redis_client)
    assert (
        redis_client.hget(wire.cloudsettled_key(reports[0]["order_id"]), "status")
        == wire.STATUS_ERROR
    )


# --- following a run to its pull request -----------------------------------


def test_a_finished_run_is_reported_once_with_its_pr_link(
    CursorCloudFactory, fake_cloud_factory, redis_client, read_stream
) -> None:
    """A PR URL hands the run to GitHub: cancel the VM, do not declare finished."""
    order_id = place_order(redis_client)
    CursorCloudFactory.poll_orders()
    agent_id = fake_cloud_factory.launches[0]["agent_id"]

    # Still working: the registry updates, but nothing is announced.
    assert CursorCloudFactory.poll_runs() == 0
    assert runs_on(redis_client)[agent_id]["status"] == wire.STATUS_RUNNING
    assert finished(read_stream) == []

    CursorCloudFactory.poll_runs()

    assert fake_cloud_factory.cancelled == [agent_id]
    assert agent_id not in runs_on(redis_client)
    stored = redis_client.hgetall(wire.cloudsettled_key(order_id))
    assert stored["status"] == wire.STATUS_FINISHED
    assert "/pull/" in stored["pr_url"]
    assert finished(read_stream) == [], "handoff must not publish success CLOUDFINISHED"

    # Handed off: the live hash is gone, so it is not polled again.
    assert CursorCloudFactory.poll_runs() == 0
    assert len(finished(read_stream)) == 0
    assert fake_cloud_factory.cancelled == [agent_id]


class _ScriptedRuntime:
    """Poll answers in order, so a test can separate 'URL visible' from 'finished'."""

    def __init__(self, polls: list[RunStatus]) -> None:
        self._polls = list(polls)
        self.cancelled: list[str] = []

    def launch(self, order: dict[str, Any]) -> RunHandle:
        _ = order
        return RunHandle(run_key="bc-fix0001", run_id="run-fix")

    def poll(self, run_key: str) -> RunStatus:
        _ = run_key
        if self._polls:
            return self._polls.pop(0)
        return RunStatus(status=wire.STATUS_RUNNING)

    def cancel(self, run_key: str) -> None:
        self.cancelled.append(run_key)


def _manager_for(redis_client, runtime: _ScriptedRuntime):
    from CloudFactoryManager.manager import CloudFactoryManager

    manager = CloudFactoryManager(
        redis=redis_client,
        runtime=runtime,
        sink_id=TEST_SINK_ID,
        run_poll_interval=0.0,
        retry_delay=0.0,
    )
    manager.ensure_listen()
    return manager


def test_a_fix_on_an_existing_pr_ignores_that_url_until_the_agent_finishes(
    redis_client, read_stream
) -> None:
    """The branch already has a pull request. Its URL is not a handoff.

    Merge Resolver sets ``ref`` to the PR head. Cursor reports that URL as
    soon as the run exists, which used to cancel the fixer before it pushed.
    """
    branch = "cursor/weaponworkshop-formation-flight-ed2e"
    pr_url = "https://github.com/acme/widgets/pull/27"
    runtime = _ScriptedRuntime(
        [
            RunStatus(status=wire.STATUS_RUNNING, result=pr_url),
            RunStatus(
                status=wire.STATUS_RUNNING,
                result=pr_url,
                provider_finished=True,
            ),
        ]
    )
    manager = _manager_for(redis_client, runtime)
    place_order(redis_client, ref=branch, issue="27", title="merge-fix-pr-27")

    assert manager.poll_orders() == 1
    stored = runs_on(redis_client)["bc-fix0001"]
    assert stored["ref"] == branch
    assert stored["issue"] == "27"

    assert manager.poll_runs() == 0
    assert runtime.cancelled == []
    assert runs_on(redis_client)["bc-fix0001"]["pr_url"] == ""
    assert runs_on(redis_client)["bc-fix0001"]["status"] == wire.STATUS_RUNNING
    assert finished(read_stream) == []
    assert [agent_id for agent_id, _run in manager.live_runs()] == ["bc-fix0001"]

    assert manager.poll_runs() == 1
    assert runtime.cancelled == ["bc-fix0001"]
    handed = runs_on(redis_client)["bc-fix0001"]
    assert handed["pr_url"] == pr_url
    assert handed["status"] == wire.STATUS_RUNNING
    assert finished(read_stream) == []
    assert manager.live_runs() == []


def test_a_finished_fix_with_no_new_pr_is_not_an_error(
    redis_client, read_stream
) -> None:
    """Pushing onto the existing branch opens nothing. Finished is the pull.

    Poll rewrites SDK finished-with-no-URL into ``error``. For a merge-fix
    that rewrite is the existing pull, named by the order's issue number.
    """
    runtime = _ScriptedRuntime(
        [
            RunStatus(
                status=wire.STATUS_ERROR,
                result="",
                provider_finished=True,
                detail="PR #12 is mergeable and nothing else is needed",
            )
        ]
    )
    manager = _manager_for(redis_client, runtime)
    place_order(
        redis_client,
        ref="cursor/add-widget-tests-ed2e",
        issue="12",
        title="merge-fix-pr-12",
    )
    assert manager.poll_orders() == 1

    assert manager.poll_runs() == 1

    assert runtime.cancelled == ["bc-fix0001"]
    handed = runs_on(redis_client)["bc-fix0001"]
    assert handed["pr_url"] == "https://github.com/acme/widgets/pull/12"
    assert handed["status"] == wire.STATUS_RUNNING
    assert finished(read_stream) == []
    assert manager.live_runs() == []


def test_a_failed_fix_stays_a_failure_when_the_branch_already_has_a_pr(
    redis_client, read_stream
) -> None:
    """The existing URL must not turn a real error into a handoff."""
    pr_url = "https://github.com/acme/widgets/pull/12"
    runtime = _ScriptedRuntime(
        [
            RunStatus(
                status=wire.STATUS_ERROR,
                result=pr_url,
                detail="the agent could not find the file",
            )
        ]
    )
    manager = _manager_for(redis_client, runtime)
    place_order(redis_client, ref="cursor/add-widget-tests-ed2e", issue="12")
    assert manager.poll_orders() == 1

    assert manager.poll_runs() == 1

    reports = finished(read_stream)
    assert len(reports) == 1
    assert reports[0]["status"] == wire.STATUS_ERROR
    assert reports[0]["pr_url"] == ""
    assert "bc-fix0001" not in runs_on(redis_client)
    assert (
        redis_client.hget(wire.cloudsettled_key(reports[0]["order_id"]), "status")
        == wire.STATUS_ERROR
    )
    assert runtime.cancelled == ["bc-fix0001"]


def test_a_normal_order_that_finishes_without_a_pr_is_still_an_error(
    redis_client, read_stream
) -> None:
    """``provider_finished`` does not make a branch with no pull a success."""
    runtime = _ScriptedRuntime(
        [RunStatus(status=wire.STATUS_ERROR, provider_finished=True)]
    )
    manager = _manager_for(redis_client, runtime)
    place_order(redis_client)
    assert manager.poll_orders() == 1

    assert manager.poll_runs() == 1

    reports = finished(read_stream)
    assert len(reports) == 1
    assert reports[0]["status"] == wire.STATUS_ERROR
    assert reports[0]["pr_url"] == ""
    assert "bc-fix0001" not in runs_on(redis_client)


def test_an_explicit_base_ref_still_hands_off_on_the_first_pr_url(
    redis_client, read_stream
) -> None:
    """``ref=dev`` is a clone base, not a pull that already exists."""
    pr_url = "https://github.com/acme/widgets/pull/4"
    runtime = _ScriptedRuntime(
        [RunStatus(status=wire.STATUS_RUNNING, result=pr_url)]
    )
    manager = _manager_for(redis_client, runtime)
    order_id = place_order(redis_client, ref="dev")
    assert manager.poll_orders() == 1

    assert manager.poll_runs() == 1

    assert runtime.cancelled == ["bc-fix0001"]
    assert "bc-fix0001" not in runs_on(redis_client)
    stored = redis_client.hgetall(wire.cloudsettled_key(order_id))
    assert stored["status"] == wire.STATUS_FINISHED
    assert stored["pr_url"] == pr_url
    assert finished(read_stream) == []


def test_a_finished_fix_with_no_pull_number_is_not_an_error(
    redis_client, read_stream
) -> None:
    """No URL and no issue number still must not publish ``CLOUDFINISHED`` error."""
    runtime = _ScriptedRuntime(
        [RunStatus(status=wire.STATUS_ERROR, provider_finished=True)]
    )
    manager = _manager_for(redis_client, runtime)
    place_order(redis_client, ref="cursor/orphan-branch-ed2e")
    assert manager.poll_orders() == 1

    assert manager.poll_runs() == 1

    assert finished(read_stream) == []
    stored = runs_on(redis_client)["bc-fix0001"]
    assert stored["status"] == wire.STATUS_FINISHED
    assert stored["pr_url"] == ""
    assert runtime.cancelled == ["bc-fix0001"]
    assert manager.live_runs() == []


def test_only_unfinished_runs_are_polled(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    """A handed-off or failed run asked about again is a rate limit spent on old news."""
    seed_run(redis_client, agent_id="bc-done01", status=wire.STATUS_ERROR)
    seed_run(
        redis_client,
        agent_id="bc-pr01",
        pr_url="https://github.com/acme/widgets/pull/1",
    )
    live = seed_run(redis_client, agent_id="bc-live01")

    assert [agent_id for agent_id, _run in CursorCloudFactory.live_runs()] == [live]


def test_cancelling_a_run_stops_it_and_says_so(
    CursorCloudFactory, fake_cloud_factory, redis_client, read_stream
) -> None:
    """Aborting a run stops the VM and files the order as failed."""
    order_id = place_order(redis_client)
    CursorCloudFactory.poll_orders()
    agent_id = fake_cloud_factory.launches[0]["agent_id"]

    assert CursorCloudFactory.cancel(agent_id) is True

    assert fake_cloud_factory.cancelled == [agent_id]
    assert agent_id not in runs_on(redis_client)
    assert (
        redis_client.hget(wire.cloudsettled_key(order_id), "status")
        == wire.STATUS_ERROR
    )
    assert finished(read_stream)[-1]["status"] == wire.STATUS_ERROR
    assert CursorCloudFactory.poll_runs() == 0, "an aborted run is already accounted for"


def test_an_abort_recorded_on_the_board_stops_the_vm(
    CursorCloudFactory, fake_cloud_factory, redis_client, read_stream
) -> None:
    """The board writes error and leaves the hash. The VM still has to stop."""
    order_id = place_order(redis_client)
    CursorCloudFactory.poll_orders()
    agent_id = fake_cloud_factory.launches[0]["agent_id"]
    wire.publish_finished(
        redis_client,
        wire.cloudfinished_fields(
            order_id=order_id,
            status=wire.STATUS_ERROR,
            agent_id=agent_id,
        ),
    )

    assert CursorCloudFactory.poll_runs(force=True) == 1

    assert fake_cloud_factory.cancelled == [agent_id]
    assert agent_id not in runs_on(redis_client)
    assert (
        redis_client.hget(wire.cloudsettled_key(order_id), "status")
        == wire.STATUS_ERROR
    )
    assert [item["status"] for item in finished(read_stream)] == [wire.STATUS_ERROR]


def test_rejecting_an_unlaunched_order_cancels_it_without_starting_an_agent(
    CursorCloudFactory, fake_cloud_factory, redis_client, read_stream
) -> None:
    order_id = place_order(redis_client)

    assert CursorCloudFactory.reject(order_id) is True
    assert CursorCloudFactory.poll_orders() == 0

    assert fake_cloud_factory.launches == []
    assert runs_on(redis_client) == {}
    reports = finished(read_stream)
    assert len(reports) == 1
    assert reports[0]["status"] == wire.STATUS_CANCELLED
    assert reports[0]["order_id"] == order_id
    assert reports[0]["agent_id"] == ""
    assert pending_orders(CursorCloudFactory) == 0


def test_rejecting_a_live_run_cancels_the_agent(
    CursorCloudFactory, fake_cloud_factory, redis_client, read_stream
) -> None:
    order_id = place_order(redis_client)
    CursorCloudFactory.poll_orders()
    agent_id = fake_cloud_factory.launches[0]["agent_id"]

    assert CursorCloudFactory.reject(order_id) is True
    assert fake_cloud_factory.cancelled == [agent_id]
    assert agent_id not in runs_on(redis_client)
    assert (
        redis_client.hget(wire.cloudsettled_key(order_id), "status")
        == wire.STATUS_CANCELLED
    )
    assert finished(read_stream)[-1]["status"] == wire.STATUS_CANCELLED


# --- the real runtime's cloud options --------------------------------------


def test_the_cloud_runtime_asks_for_a_pr_and_never_runs_locally(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The SDK defaults to local when neither runtime is set, which would be silent.

    Cut above ``cursor_sdk`` rather than at the network, because the bug this
    guards against is a missing keyword argument, not a bad response. The
    production path is async (Windows cannot ``select()`` a pipe); this test
    still inspects the ``cloud=`` options the runtime would pass. Empty ``ref``
    resolves ``startingRef`` from the remote. This remote lists ``dev`` and
    ``main``; ``dev`` wins.
    """
    import asyncio

    from CloudFactoryManager.runtime import CursorCloudFactory, prompt_for
    from samdesk_contracts import RunHandle

    created: dict = {}
    prompts: list[str] = []

    class _StubOptions:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs

    async def fake_launch(*, model, cloud, instructions, title, **_kw):
        created["model"] = model
        created["cloud"] = cloud
        prompts.append(prompt_for(instructions=instructions, title=title))
        return RunHandle(run_key="bc-stub001", run_id="run-1")

    runtime = CursorCloudFactory(api_key="key")
    _remote_has(monkeypatch, "main", "dev")

    async def _connected(_url: str) -> None:
        return None

    monkeypatch.setattr(runtime, "_confirm_repo_connected", _connected)
    monkeypatch.setattr(runtime, "_options_cls", lambda: _StubOptions)
    monkeypatch.setattr(runtime, "_async_launch", fake_launch)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))

    handle = runtime.launch(
        {
            "repo_url": REPO_URL,
            "instructions": INSTRUCTIONS,
            "title": TITLE,
            "model": "auto",
        }
    )

    assert handle.run_key == "bc-stub001"
    assert handle.run_id == "run-1"
    options = created["cloud"].kwargs
    assert options["repos"] == [{"url": REPO_URL, "startingRef": "dev"}]
    assert options["auto_create_pr"] is True
    assert options["skip_reviewer_request"] is True
    assert "ref" not in options
    assert INSTRUCTIONS in prompts[0]
    assert TITLE in prompts[0]

    runtime.launch(
        {
            "repo_url": REPO_URL,
            "instructions": INSTRUCTIONS,
            "title": TITLE,
            "model": "auto",
            "ref": "main",
        }
    )
    assert created["cloud"].kwargs["repos"] == [
        {"url": REPO_URL, "startingRef": "main"}
    ]


def test_the_smoke_repo_is_identified_by_name_not_owner_slash_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cursor prints nameWithOwner; SamDesk's name is the last path segment."""
    from CloudFactoryManager.runtime import canonical_github_repo, cloud_launch_options
    from ticket_dispatcher_app import normalize_repo_url, parse_github_repo

    git_url = "https://github.com/SamJBoyer/SMOKETESTREPO.git"
    owner, repo = parse_github_repo(git_url)
    assert repo == "SMOKETESTREPO"
    assert owner == "SamJBoyer"
    assert normalize_repo_url(git_url, owner, repo) == (
        "https://github.com/SamJBoyer/SMOKETESTREPO"
    )

    url, name = canonical_github_repo(git_url)
    assert name == "SMOKETESTREPO"
    assert "/" not in name
    assert url == "https://github.com/SamJBoyer/SMOKETESTREPO"

    _remote_has(monkeypatch, "dev")
    options = cloud_launch_options(repo_url=git_url)
    assert options["repos"][0]["url"] == url
    assert options["repos"][0]["url"].rsplit("/", 1)[-1] == "SMOKETESTREPO"

    slug_url, slug_name = canonical_github_repo("SamJBoyer/SMOKETESTREPO")
    assert slug_name == "SMOKETESTREPO"
    assert slug_url == url


def test_cloud_agent_options_serialize_repo_urls_as_mappings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bare URL in ``repos`` is what production logged as a dict() failure."""
    pytest.importorskip("cursor_sdk")
    from cursor_sdk import CloudAgentOptions
    from CloudFactoryManager.runtime import cloud_launch_options

    _remote_has(monkeypatch, "dev", "main")
    payload = CloudAgentOptions(**cloud_launch_options(repo_url=REPO_URL)).to_json()
    assert payload["repos"] == [{"url": REPO_URL, "startingRef": "dev"}]
    assert payload["autoCreatePr"] is True
    assert payload["skipReviewerRequest"] is True

    with_ref = CloudAgentOptions(
        **cloud_launch_options(repo_url=REPO_URL, ref="main")
    ).to_json()
    assert with_ref["repos"] == [{"url": REPO_URL, "startingRef": "main"}]
    assert "env" not in payload

    on_machine = CloudAgentOptions(
        **cloud_launch_options(repo_url=REPO_URL, machine="devbox")
    ).to_json()
    assert on_machine["env"] == {
        "type": "CLOUD_ENVIRONMENT_TYPE_MACHINE",
        "name": "devbox",
    }
    assert on_machine["repos"] == [{"url": REPO_URL, "startingRef": "dev"}]


def test_poll_asks_the_run_because_a_cloud_agent_carries_no_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``agents.get`` cannot answer this question, and fails silently when asked.

    For a cloud agent ``SDKAgentInfo.status`` is ``None`` and no field anywhere
    on it holds a pull request, so polling the agent reports ``running`` with
    no PR forever: the manager never hands off and the VM keeps writing. Nothing
    raises, which is why this needs a test rather than a log.
    ``runtime="cloud"`` is part of the contract too — without it the SDK checks
    the local run store and raises ``AgentNotFoundError``.

    SDK ``finished`` / ``completed`` / ``success`` is not SamDesk finished.
    A PR URL is only a kill switch for the VM; CLOUDFINISHED is not the
    success path.
    """
    import asyncio
    from types import SimpleNamespace

    from CloudFactoryManager.runtime import CursorCloudFactory

    pr_url = "https://github.com/acme/widgets/pull/3"
    asked: list[tuple[str, str | None]] = []

    class _Agents:
        async def get(self, agent_id, api_key=None):
            raise AssertionError("poll must not ask the agent for run state")

    class _Client:
        agents = _Agents()

        def __init__(self, runs) -> None:
            self._runs = runs

        async def list_runs(self, agent_id, *, runtime=None, api_key=None):
            asked.append((agent_id, runtime))
            return self._runs

    def _run(status: str, *, created_at: str, branches=()) -> SimpleNamespace:
        return SimpleNamespace(
            id="run-1",
            created_at=created_at,
            status=status,
            git=SimpleNamespace(branches=branches),
        )

    def poll_against(runs) -> object:
        runtime = CursorCloudFactory(api_key="key")
        client = _Client(runs)

        async def fake_client():
            return client

        monkeypatch.setattr(runtime, "_ensure_client", fake_client)
        monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
        return runtime.poll("bc-abc123")

    branch = SimpleNamespace(
        repo_url="github.com/acme/widgets",
        branch="cursor/document-the-frame-pump-reset",
        pr_url=pr_url,
    )
    state = poll_against([_run("finished", created_at="01", branches=(branch,))])
    assert state.status == wire.STATUS_RUNNING
    assert state.status != wire.STATUS_FINISHED
    assert state.provider_finished is True
    assert state.result == pr_url, "the PR lives at run.git.branches[*].pr_url"
    assert asked == [("bc-abc123", "cloud")]

    still_running = poll_against(
        [_run("running", created_at="01", branches=(branch,))]
    )
    assert still_running.status == wire.STATUS_RUNNING
    assert still_running.provider_finished is False
    assert still_running.result == pr_url

    gone = poll_against([_run("finished", created_at="01")])
    assert gone.status == wire.STATUS_ERROR
    assert gone.provider_finished is True
    assert gone.result == ""

    # An agent Cursor has not opened a run for yet is still running, not finished.
    assert poll_against([]).status == wire.STATUS_RUNNING
    assert poll_against([]).provider_finished is False

    # Several runs on one agent: the newest is the one that says where it got to.
    newest = poll_against(
        [
            _run("finished", created_at="01", branches=(branch,)),
            _run("running", created_at="02"),
        ]
    )
    assert newest.status == wire.STATUS_RUNNING
    assert newest.provider_finished is False
    assert newest.result == ""


def test_cancel_stops_the_cloud_run_and_does_not_close_the_agent(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``AsyncAgent.close`` sends CloseAgent. The VM stops on CancelRun.

    cursor-sdk's agent has ``close()`` and no ``cancel`` or ``stop``. Walking
    that list logs ``via close()`` and leaves the run spending. Cancel has to
    hit ``client.cancel_run(run_id, agent_id=...)`` for the newest cloud run.
    """
    import asyncio
    import logging
    from types import SimpleNamespace

    cursor_sdk = pytest.importorskip("cursor_sdk")
    from CloudFactoryManager.runtime import CursorCloudFactory

    closed: list[object] = []
    cancelled: list[tuple[str, str | None]] = []
    listed: list[tuple[str, str | None]] = []

    class _Client:
        async def list_runs(self, agent_id, *, runtime=None, api_key=None, **_kwargs):
            listed.append((agent_id, runtime))
            assert api_key == "key"
            return [
                SimpleNamespace(id="run-old", created_at="01", status="running"),
                SimpleNamespace(id="run-new", created_at="02", status="running"),
            ]

        async def cancel_run(self, run_id, *, agent_id=None):
            cancelled.append((run_id, agent_id))

        def _unregister_custom_tools(self, agent_id):
            closed.append(("unregister", agent_id))

        async def _agent_unary(self, method, payload, **_kwargs):
            closed.append((method, payload.get("agentId")))

    client = _Client()
    agent = cursor_sdk.AsyncAgent(client=client, agent_id="bc-03fd7060", model=None)
    assert callable(agent.close)
    assert not callable(getattr(agent, "cancel", None))
    assert not callable(getattr(agent, "stop", None))

    class _Agents:
        async def resume(self, agent_id, options=None):
            return agent

    client.agents = _Agents()

    runtime = CursorCloudFactory(api_key="key")

    async def fake_client():
        return client

    monkeypatch.setattr(runtime, "_ensure_client", fake_client)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))

    with caplog.at_level(logging.INFO, logger="CursorCloudFactory.runtime"):
        runtime.cancel("bc-03fd7060")

    assert cancelled == [("run-new", "bc-03fd7060")]
    assert listed == [("bc-03fd7060", "cloud")]
    assert closed == [], "close() must not stand in for stopping the run"
    assert "via cancel_run()" in caplog.text
    assert "via close()" not in caplog.text


def test_cancel_uses_run_cancel_when_the_client_cannot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``AsyncRun.cancel`` is the stop when the client has no ``cancel_run``."""
    import asyncio

    from CloudFactoryManager.runtime import CursorCloudFactory

    class _Run:
        id = "run-9"
        created_at = "02"

        def __init__(self) -> None:
            self.cancelled = False

        async def cancel(self) -> None:
            self.cancelled = True

    run = _Run()

    class _Agent:
        async def close(self) -> None:
            raise AssertionError("close() does not stop the run")

    class _Agents:
        async def resume(self, agent_id, options=None):
            return _Agent()

    class _Client:
        agents = _Agents()

        async def list_runs(self, agent_id, *, runtime=None, api_key=None, **_kwargs):
            return [run]

    runtime = CursorCloudFactory(api_key="key")

    async def fake_client():
        return _Client()

    monkeypatch.setattr(runtime, "_ensure_client", fake_client)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
    runtime.cancel("bc-abc")
    assert run.cancelled is True


def test_cancel_with_no_run_does_not_pretend_close_stopped_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No run means CancelRun has nothing to target. ``close()`` is not success."""
    import asyncio

    from CloudFactoryManager.runtime import CursorCloudFactory

    class _Agent:
        def __init__(self) -> None:
            self.closed = False

        async def close(self) -> None:
            self.closed = True

    agent = _Agent()

    class _Agents:
        async def resume(self, agent_id, options=None):
            return agent

    class _Client:
        agents = _Agents()

        async def list_runs(self, agent_id, *, runtime=None, api_key=None, **_kwargs):
            return []

    runtime = CursorCloudFactory(api_key="key")

    async def fake_client():
        return _Client()

    monkeypatch.setattr(runtime, "_ensure_client", fake_client)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
    with pytest.raises(AgentRunError, match="cannot be cancelled"):
        runtime.cancel("bc-norun")
    assert agent.closed is False


def _cancel_client(monkeypatch, *, status: str, cancel_error: BaseException | None = None):
    """A cloud client whose newest run has ``status``. ``cancel_run`` is counted."""
    import asyncio
    from types import SimpleNamespace

    from CloudFactoryManager.runtime import CursorCloudFactory

    cancelled: list[tuple[str, str | None]] = []

    class _Client:
        async def list_runs(self, agent_id, *, runtime=None, api_key=None, **_kwargs):
            _ = agent_id, runtime, api_key
            return [
                SimpleNamespace(
                    id="run-done",
                    created_at="01",
                    status=status,
                    git=SimpleNamespace(branches=()),
                )
            ]

        async def cancel_run(self, run_id, *, agent_id=None):
            cancelled.append((run_id, agent_id))
            if cancel_error is not None:
                raise cancel_error

    runtime = CursorCloudFactory(api_key="key")

    async def fake_client():
        return _Client()

    monkeypatch.setattr(runtime, "_ensure_client", fake_client)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
    return runtime, cancelled


@pytest.mark.parametrize("status", ["finished", "error", "cancelled", "expired"])
def test_cancel_of_a_terminal_run_does_not_call_cancel_run(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """Cursor rejects CancelRun once the run is terminal. That stop is done."""
    runtime, cancelled = _cancel_client(monkeypatch, status=status)
    runtime.cancel("bc-done")
    assert cancelled == []


def test_cancel_treats_run_not_cancellable_as_already_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The run can finish between the status read and CancelRun."""
    runtime, cancelled = _cancel_client(
        monkeypatch,
        status="running",
        cancel_error=RuntimeError(
            "invalid_argument: [run_not_cancellable] Run is already finished"
        ),
    )
    runtime.cancel("bc-done")
    assert cancelled == [("run-done", "bc-done")]


def test_cancel_of_a_live_run_still_raises_when_the_stop_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, cancelled = _cancel_client(
        monkeypatch, status="running", cancel_error=RuntimeError("unavailable")
    )
    with pytest.raises(AgentRunError, match="cannot be cancelled"):
        runtime.cancel("bc-done")
    assert cancelled == [("run-done", "bc-done")]


def test_a_send_failure_cancels_the_run_instead_of_closing_the_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A half-started agent is the same trap: ``close()`` leaves the VM up."""
    import asyncio
    from types import SimpleNamespace

    from CloudFactoryManager.runtime import CursorCloudFactory

    cancelled: list[tuple[str, str | None]] = []

    class _Agent:
        agent_id = "bc-half"

        def __init__(self) -> None:
            self.closed = False

        async def send(self, _prompt):
            raise RuntimeError("send failed after the agent existed")

        async def close(self) -> None:
            self.closed = True

    agent = _Agent()

    class _Agents:
        async def create(self, **_kwargs):
            return agent

    class _Repos:
        async def list(self, api_key=None):
            return [SimpleNamespace(url=REPO_URL)]

    class _Client:
        agents = _Agents()
        repositories = _Repos()

        async def list_runs(self, agent_id, *, runtime=None, api_key=None, **_kwargs):
            assert agent_id == "bc-half"
            assert runtime == "cloud"
            return [SimpleNamespace(id="run-half", created_at="01", status="running")]

        async def cancel_run(self, run_id, *, agent_id=None):
            cancelled.append((run_id, agent_id))

    runtime = CursorCloudFactory(api_key="key")

    async def fake_client():
        return _Client()

    monkeypatch.setattr(runtime, "_ensure_client", fake_client)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
    monkeypatch.setattr(runtime, "_options_cls", lambda: SimpleNamespace)
    monkeypatch.setattr(
        "CloudFactoryManager.runtime.fetch_remote_head_names",
        lambda repo_url: {"dev"},
    )

    with pytest.raises(AgentStartupError, match="would not accept work"):
        runtime.launch(
            {
                "repo_url": REPO_URL,
                "instructions": INSTRUCTIONS,
                "title": TITLE,
            }
        )
    assert cancelled == [("run-half", "bc-half")]
    assert agent.closed is False


def test_a_send_failure_with_no_run_does_not_close_the_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing to CancelRun yet. Closing the handle must not count as cleanup."""
    import asyncio
    from types import SimpleNamespace

    from CloudFactoryManager.runtime import CursorCloudFactory

    class _Agent:
        agent_id = "bc-idle"

        def __init__(self) -> None:
            self.closed = False

        async def send(self, _prompt):
            raise RuntimeError("send failed before a run existed")

        async def close(self) -> None:
            self.closed = True

    agent = _Agent()

    class _Agents:
        async def create(self, **_kwargs):
            return agent

    class _Repos:
        async def list(self, api_key=None):
            return [SimpleNamespace(url=REPO_URL)]

    class _Client:
        agents = _Agents()
        repositories = _Repos()

        async def list_runs(self, agent_id, *, runtime=None, api_key=None, **_kwargs):
            return []

    runtime = CursorCloudFactory(api_key="key")

    async def fake_client():
        return _Client()

    monkeypatch.setattr(runtime, "_ensure_client", fake_client)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
    monkeypatch.setattr(runtime, "_options_cls", lambda: SimpleNamespace)

    with pytest.raises(AgentStartupError, match="would not accept work"):
        runtime.launch(
            {
                "repo_url": REPO_URL,
                "instructions": INSTRUCTIONS,
                "title": TITLE,
                "ref": "dev",
            }
        )
    assert agent.closed is False


def test_an_unknown_status_is_treated_as_still_running() -> None:
    """Guessing 'finished' would close a run that is still writing to a branch."""
    from samdesk_contracts.wire.factory import normalize_status

    assert normalize_status("CREATING") == wire.STATUS_RUNNING
    assert normalize_status("something new") == wire.STATUS_RUNNING
    assert normalize_status("") == wire.STATUS_RUNNING
    assert normalize_status("FINISHED") == wire.STATUS_FINISHED
    assert normalize_status("failed") == wire.STATUS_ERROR


def test_a_launch_failure_keeps_cursors_retry_advice() -> None:
    """Dropping ``retryable`` would turn a rate limit into a lost order."""
    from CloudFactoryManager.runtime import CursorCloudFactory

    class Refusal(Exception):
        message = "rate limited"
        is_retryable = True
        retry_after = 12

    error = CursorCloudFactory._startup_error(Refusal(), "launch refused")
    assert isinstance(error, AgentStartupError)
    assert error.retryable is True
    assert error.retry_after == 12
    assert "rate limited" in str(error)


def test_a_branch_verification_error_names_the_github_connection() -> None:
    """Cursor blames the ref; the log has to say it is the GitHub app."""
    from CloudFactoryManager.runtime import CursorCloudFactory

    class Refusal(Exception):
        message = "[validation_error] Failed to verify existence of branch 'dev'"

    error = CursorCloudFactory._startup_error(Refusal(), "cloud agent could not be created")
    assert isinstance(error, AgentStartupError)
    assert "Failed to verify existence of branch" in str(error)
    assert "GitHub app" in str(error)
    assert "CURSOR_API_KEY" in str(error)


def test_listed_repo_urls_read_the_shapes_the_sdk_actually_returns() -> None:
    from types import SimpleNamespace

    from CloudFactoryManager.runtime import listed_repo_urls, repo_is_connected

    assert listed_repo_urls(
        [SimpleNamespace(url="https://github.com/acme/widgets.git")]
    ) == ["https://github.com/acme/widgets.git"]
    assert listed_repo_urls(
        SimpleNamespace(repositories=[{"url": "https://github.com/acme/widgets"}])
    ) == ["https://github.com/acme/widgets"]
    assert listed_repo_urls("https://github.com/acme/widgets") == [
        "https://github.com/acme/widgets"
    ]
    assert repo_is_connected(
        "https://github.com/acme/widgets",
        ["https://github.com/acme/widgets.git"],
    )
    assert not repo_is_connected(
        "https://github.com/acme/widgets",
        ["https://github.com/acme/other"],
    )


def test_launch_refuses_when_cursor_cannot_see_the_repo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Starting the VM first is what used to log a missing branch for 15s."""
    import asyncio
    from types import SimpleNamespace

    from CloudFactoryManager.runtime import CursorCloudFactory

    created: list[object] = []

    class _Agents:
        async def create(self, **kwargs):
            created.append(kwargs)
            raise AssertionError("must not create an agent for an unconnected repo")

    class _Client:
        agents = _Agents()

        async def list_repositories(self):
            return []

    runtime = CursorCloudFactory(api_key="key")

    async def fake_client():
        return _Client()

    monkeypatch.setattr(runtime, "_ensure_client", fake_client)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
    monkeypatch.setattr(runtime, "_options_cls", lambda: SimpleNamespace)
    _refuse_branch_lookup(monkeypatch)

    with pytest.raises(AgentStartupError, match="empty repository list") as caught:
        runtime.launch(
            {
                "repo_url": REPO_URL,
                "instructions": INSTRUCTIONS,
                "title": TITLE,
            }
        )
    assert "GitHub app" in str(caught.value)
    assert "missing-branch" in str(caught.value)
    assert created == []


def test_launch_refuses_when_the_repo_is_missing_from_cursors_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from types import SimpleNamespace

    from CloudFactoryManager.runtime import CursorCloudFactory

    created: list[object] = []

    class _Agents:
        async def create(self, **kwargs):
            created.append(kwargs)
            raise AssertionError("must not create an agent for an unconnected repo")

    class _Repos:
        async def list(self, api_key=None):
            return [SimpleNamespace(url="https://github.com/acme/other")]

    class _Client:
        agents = _Agents()
        repositories = _Repos()

    runtime = CursorCloudFactory(api_key="key")

    async def fake_client():
        return _Client()

    monkeypatch.setattr(runtime, "_ensure_client", fake_client)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
    monkeypatch.setattr(runtime, "_options_cls", lambda: SimpleNamespace)
    _refuse_branch_lookup(monkeypatch)

    with pytest.raises(AgentStartupError, match="not connected to Cursor") as caught:
        runtime.launch(
            {
                "repo_url": REPO_URL,
                "instructions": INSTRUCTIONS,
                "title": TITLE,
            }
        )
    assert "missing-branch" in str(caught.value)
    assert created == []


def test_launch_proceeds_when_the_repo_is_on_cursors_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from types import SimpleNamespace

    from CloudFactoryManager.runtime import CursorCloudFactory
    from samdesk_contracts import RunHandle

    created: list[object] = []

    class _Agent:
        agent_id = "bc-listed01"

        async def send(self, _prompt):
            return SimpleNamespace(id="run-1")

    class _Agents:
        async def create(self, **kwargs):
            created.append(kwargs)
            return _Agent()

    class _Repos:
        async def list(self, api_key=None):
            return [SimpleNamespace(url=REPO_URL)]

    class _Client:
        agents = _Agents()
        repositories = _Repos()

    runtime = CursorCloudFactory(api_key="key")

    async def fake_client():
        return _Client()

    monkeypatch.setattr(runtime, "_ensure_client", fake_client)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
    monkeypatch.setattr(runtime, "_options_cls", lambda: SimpleNamespace)
    _remote_has(monkeypatch, "dev")

    handle = runtime.launch(
        {
            "repo_url": REPO_URL + ".git",
            "instructions": INSTRUCTIONS,
            "title": TITLE,
        }
    )
    assert handle == RunHandle(run_key="bc-listed01", run_id="run-1")
    assert len(created) == 1


def test_launch_attaches_order_pictures_to_the_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from types import SimpleNamespace

    from CloudFactoryManager.runtime import CursorCloudFactory
    from samdesk_contracts import RunHandle

    sent: list[object] = []
    shot = "https://example.com/cloud-shot.png"

    class _Agent:
        agent_id = "bc-pics01"

        async def send(self, payload):
            sent.append(payload)
            return SimpleNamespace(id="run-1")

    class _Agents:
        async def create(self, **kwargs):
            return _Agent()

    class _Repos:
        async def list(self, api_key=None):
            return [SimpleNamespace(url=REPO_URL)]

    class _Client:
        agents = _Agents()
        repositories = _Repos()

    runtime = CursorCloudFactory(api_key="key")

    async def fake_client():
        return _Client()

    monkeypatch.setattr(runtime, "_ensure_client", fake_client)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
    monkeypatch.setattr(runtime, "_options_cls", lambda: SimpleNamespace)
    _remote_has(monkeypatch, "dev")

    handle = runtime.launch(
        {
            "repo_url": REPO_URL,
            "instructions": INSTRUCTIONS,
            "title": TITLE,
            "pictures": [shot],
        }
    )
    assert handle == RunHandle(run_key="bc-pics01", run_id="run-1")
    assert sent, "agent.send was never called"
    payload = sent[0]
    if isinstance(payload, dict):
        text = payload.get("text", "")
        images = payload.get("images") or []
    else:
        text = getattr(payload, "text", "")
        images = getattr(payload, "images", None) or []
    assert "Reference images are attached" in str(text)
    assert any(shot in str(item) for item in images)


def test_launch_inlines_private_pictures_and_still_sends_when_they_are_omitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from types import SimpleNamespace

    import CloudFactoryManager.runtime as runtime_module
    from CloudFactoryManager.runtime import CursorCloudFactory
    from samdesk_contracts import RunHandle
    from samdesk_contracts.human_gate import IssuePicture

    sent: list[object] = []
    private = "https://github.com/user-attachments/assets/deadbeef"

    class _Agent:
        agent_id = "bc-pics02"

        async def send(self, payload):
            sent.append(payload)
            return SimpleNamespace(id="run-2")

    class _Agents:
        async def create(self, **kwargs):
            return _Agent()

    class _Repos:
        async def list(self, api_key=None):
            return [SimpleNamespace(url=REPO_URL)]

    class _Client:
        agents = _Agents()
        repositories = _Repos()

    runtime = CursorCloudFactory(api_key="key")

    async def fake_client():
        return _Client()

    monkeypatch.setattr(runtime, "_ensure_client", fake_client)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
    monkeypatch.setattr(runtime, "_options_cls", lambda: SimpleNamespace)
    _remote_has(monkeypatch, "dev")

    def inline(urls, **kwargs):
        return [IssuePicture(data=b"\x89PNG\r\n\x1a\n", mime_type="image/png")], []

    monkeypatch.setattr(runtime_module, "resolve_issue_pictures", inline)
    handle = runtime.launch(
        {
            "repo_url": REPO_URL,
            "instructions": INSTRUCTIONS,
            "title": TITLE,
            "issue": "145",
            "pictures": [private],
        }
    )
    assert handle == RunHandle(run_key="bc-pics02", run_id="run-2")
    payload = sent[-1]
    images = (
        payload.get("images")
        if isinstance(payload, dict)
        else getattr(payload, "images", None)
    )
    assert images
    blob = str(images[0])
    assert private not in blob
    assert "89PNG" in blob or getattr(images[0], "data", "") or (
        isinstance(images[0], dict) and images[0].get("data")
    )

    def omit(urls, **kwargs):
        return [], list(urls)

    monkeypatch.setattr(runtime_module, "resolve_issue_pictures", omit)
    handle = runtime.launch(
        {
            "repo_url": REPO_URL,
            "instructions": INSTRUCTIONS,
            "title": TITLE,
            "issue": "145",
            "pictures": [private],
        }
    )
    assert handle.run_key == "bc-pics02"
    assert isinstance(sent[-1], str)


# --- the frontend ----------------------------------------------------------


def ticket_labels(fe, column: str) -> list[str]:
    return [fe.label(suffix) for suffix in fe.suffixes(rf"^{column}_title_")]


def shows_ticket(fe, column: str, title: str) -> bool:
    for label in ticket_labels(fe, column):
        stem = label.rstrip("…")
        if stem and (stem in title or title in label):
            return True
    return False


@pytest.mark.canvas
def test_ticket_dispatcher_publishes_a_work_hash(
    harness, redis_client, fake_gh, workorders, CursorCloudFactory, fake_cloud_factory
) -> None:
    fake_gh.add_issue(41, TITLE, INSTRUCTIONS)
    dispatcher = harness.drop("TicketDispatcher")
    factory = attach_factory(harness, dispatcher, manager=CursorCloudFactory)
    attach_git(harness, dispatcher, REPO_URL)
    signal_poll(dispatcher)
    harness.wait_for_widget(dispatcher, "ticket_btn_41")
    dispatcher.click("ticket_btn_41")

    _order_id, order = wait_delivered(harness, workorders, factory)
    assert WORK_CONTRACT_FIELDS <= set(order)
    assert order["repo_url"] == REPO_URL
    assert order["instructions"] == INSTRUCTIONS
    assert order["title"] == TITLE
    assert order["auto_pr"] == "true"
    assert order["sink_id"] == factory.member_id
    assert order["graphtype"] == "CursorCloudFactory"

    assert CursorCloudFactory.poll_orders() == 1
    harness.wait_until(
        lambda: shows_ticket(factory, "live", TITLE),
        message="the launched order to reach the CursorCloudFactory running column",
    )


@pytest.mark.canvas
def test_processed_orders_and_live_agents_share_the_factory_layout(
    harness, redis_client
) -> None:
    order_id = store_order(redis_client)
    agent_id = seed_run(redis_client)
    fe = harness.drop("CursorCloudFactory")

    harness.wait_until(
        lambda: shows_ticket(fe, "queue", TITLE),
        message="the processed order to appear",
    )
    harness.wait_until(
        lambda: shows_ticket(fe, "live", TITLE),
        message="the live agent to appear",
    )
    for label in ticket_labels(fe, "queue") + ticket_labels(fe, "live"):
        assert order_id not in label
        assert agent_id not in label
    assert fe.exists("queue_list")
    assert fe.exists("live_list")
    assert fe.exists("complete_list")
    assert fe.exists("dismiss_btn")
    assert not fe.exists("error_lamp")
    assert fe.exists("reject_btn")
    assert fe.exists("abort_btn")
    assert fe.exists("where.in")
    assert not fe.exists("draft_list")
    assert not fe.exists("docker_list")
    assert not fe.exists("send_btn")
    assert not fe.exists("repo_url")
    assert not fe.exists("instructions")
    assert not fe.exists("git_url")
    assert not fe.exists("status_lbl")
    assert not fe.exists("redis_dot")
    assert not fe.exists("detail")
    assert not fe.exists("pr_btn")
    harness.screenshot("cloud-factory-board")


@pytest.mark.canvas
def test_a_run_moves_to_complete_after_handoff(
    harness, redis_client
) -> None:
    order_id = store_order(redis_client)
    agent_id = seed_run(redis_client, order_id=order_id)
    fe = harness.drop("CursorCloudFactory")

    harness.wait_until(
        lambda: shows_ticket(fe, "live", TITLE),
        message="the live agent to appear",
    )
    assert not shows_ticket(fe, "queue", TITLE)

    pr_url = "https://github.com/acme/widgets/pull/7"
    redis_client.hset(
        wire.cloudrun_key(agent_id),
        mapping={"status": wire.STATUS_RUNNING, "pr_url": pr_url},
    )

    harness.wait_until(
        lambda: ticket_labels(fe, "live") == [] and shows_ticket(fe, "complete", TITLE),
        message="the handed-off run to leave running and show as complete",
    )
    assert not shows_ticket(fe, "queue", TITLE)


@pytest.mark.canvas
def test_each_queued_order_has_its_own_status_lamp(harness, redis_client) -> None:
    import dearpygui.dearpygui as dpg
    from samdesk_contracts.chrome import MUTED, STATUS_FAIL

    waiting_id = store_order(redis_client, title="waiting ticket")
    dead_id = store_order(redis_client, title="dead ticket")
    redis_client.xadd(
        wire.CLOUDFINISHED_STREAM,
        wire.cloudfinished_fields(
            order_id=dead_id, status=wire.STATUS_STARTUP_ERROR
        ),
    )
    fe = harness.drop("CursorCloudFactory")

    harness.wait_until(
        lambda: shows_ticket(fe, "queue", "waiting ticket")
        and shows_ticket(fe, "complete", "dead ticket")
        and not shows_ticket(fe, "queue", "dead ticket"),
        message="the waiting order to stay queued and the failed order to sit in complete",
    )
    harness.wait_until(
        lambda: fe.user_data(f"queue_lamp_{waiting_id}") == "starting"
        and fe.user_data(f"complete_lamp_{dead_id}") == wire.STATUS_STARTUP_ERROR,
        message="each order to carry its own lamp state",
    )
    assert fe.user_data(f"queue_lamp_{waiting_id}") != fe.user_data(
        f"complete_lamp_{dead_id}"
    )

    waiting_fill = _rgb(
        dpg.get_item_configuration(fe.tag(f"queue_lamp_{waiting_id}")).get("fill")
    )
    dead_fill = _rgb(
        dpg.get_item_configuration(fe.tag(f"complete_lamp_{dead_id}")).get("fill")
    )
    assert dead_fill == STATUS_FAIL[:3]
    assert waiting_fill != dead_fill
    heading = _rgb(dpg.get_item_configuration(fe.tag("queue_heading")).get("color"))
    assert heading == MUTED[:3]

    def _inside(lamp_suffix: str, well_suffix: str) -> None:
        well = fe.tag(well_suffix)
        parent = dpg.get_item_parent(fe.require(lamp_suffix))
        seen = set()
        while parent and parent not in seen:
            if parent == well:
                return
            seen.add(parent)
            parent = dpg.get_item_parent(parent)
        assert parent == well

    _inside(f"queue_lamp_{waiting_id}", "queue_list")
    _inside(f"complete_lamp_{dead_id}", "complete_list")
    harness.screenshot("queue-status-lamps")


@pytest.mark.canvas
def test_a_queued_order_blinks_the_lamp_while_no_agent_exists(
    harness, redis_client
) -> None:
    order_id = store_order(redis_client)
    fe = harness.drop("CursorCloudFactory")

    harness.wait_until(
        lambda: shows_ticket(fe, "queue", TITLE),
        message="the queued order to appear",
    )
    harness.wait_until(
        lambda: fe.user_data(f"queue_lamp_{order_id}") == "starting",
        message="the lamp to blink starting while the agent is still booting",
    )
    assert not fe.exists("error_lamp")
    assert ticket_labels(fe, "live") == []


@pytest.mark.canvas
def test_a_lost_redis_link_marks_the_column_labels(harness, redis_client) -> None:
    """The side lamp is gone, so a dead link has to show on the column labels."""
    import dearpygui.dearpygui as dpg
    from cloud_factory_frontend.app import _LIVE
    from samdesk_contracts.chrome import MUTED, STATUS_FAIL

    fe = harness.drop("CursorCloudFactory")
    board = _LIVE[fe.tag_prefix]
    assert _rgb(dpg.get_item_configuration(fe.tag("queue_heading")).get("color")) == MUTED[:3]
    assert dpg.get_value(fe.tag("queue_list_tip")) == "queued"

    url = board.redis_url
    board.redis_url = "redis://127.0.0.1:1/0"
    board._redis = None
    board._poll(force=True)

    assert _rgb(dpg.get_item_configuration(fe.tag("queue_heading")).get("color")) == STATUS_FAIL[:3]
    assert _rgb(dpg.get_item_configuration(fe.tag("live_heading")).get("color")) == STATUS_FAIL[:3]
    assert _rgb(dpg.get_item_configuration(fe.tag("complete_heading")).get("color")) == STATUS_FAIL[:3]
    assert dpg.get_value(fe.tag("queue_heading_tip")) == "offline"
    assert dpg.get_value(fe.tag("live_list_tip")) == "offline"
    assert dpg.get_value(fe.tag("complete_list_tip")) == "offline"
    assert not fe.exists("error_lamp")

    board.redis_url = url
    board._redis = None
    board._poll(force=True)
    assert _rgb(dpg.get_item_configuration(fe.tag("queue_heading")).get("color")) == MUTED[:3]
    assert dpg.get_value(fe.tag("live_heading_tip")) == "running"
    assert dpg.get_value(fe.tag("complete_heading_tip")) == "complete"

    order_id = store_order(redis_client)
    harness.wait_until(
        lambda: shows_ticket(fe, "queue", TITLE),
        message="the queued order to appear after redis returns",
    )
    board.redis_url = "redis://127.0.0.1:1/0"
    board._redis = None
    assert board.remove_queued_order(order_id) is False
    assert _rgb(dpg.get_item_configuration(fe.tag("queue_heading")).get("color")) == STATUS_FAIL[:3]
    assert shows_ticket(fe, "queue", TITLE)


@pytest.mark.canvas
def test_a_failed_redis_read_marks_the_link_and_keeps_the_row(
    harness, redis_client
) -> None:
    """Ping can succeed while a later read drops. That must not look like an empty board."""
    import dearpygui.dearpygui as dpg
    from cloud_factory_frontend.app import _LIVE
    from samdesk_contracts.chrome import STATUS_FAIL
    from redis.exceptions import RedisError

    class _ReadDrops:
        def ping(self) -> bool:
            return True

        def scan_iter(self, *args, **kwargs):
            _ = args, kwargs
            raise RedisError("lost")

    order_id = store_order(redis_client)
    fe = harness.drop("CursorCloudFactory")
    harness.wait_until(
        lambda: shows_ticket(fe, "queue", TITLE),
        message="the queued order to appear before the read fails",
    )
    board = _LIVE[fe.tag_prefix]
    board._redis = _ReadDrops()
    board._poll(force=True)

    assert _rgb(dpg.get_item_configuration(fe.tag("queue_heading")).get("color")) == STATUS_FAIL[:3]
    assert _rgb(dpg.get_item_configuration(fe.tag("live_heading")).get("color")) == STATUS_FAIL[:3]
    assert _rgb(dpg.get_item_configuration(fe.tag("complete_heading")).get("color")) == STATUS_FAIL[:3]
    assert dpg.get_value(fe.tag("queue_heading_tip")) == "offline"
    assert dpg.get_value(fe.tag("live_list_tip")) == "offline"
    assert dpg.get_value(fe.tag("complete_list_tip")) == "offline"
    assert shows_ticket(fe, "queue", TITLE)
    assert order_id in {row["order_id"] for row in board.list_queued_orders()}


@pytest.mark.canvas
def test_reject_refuses_a_queued_order_before_it_launches(
    harness, redis_client, read_stream
) -> None:
    order_id = store_order(redis_client)
    fe = harness.drop("CursorCloudFactory")

    harness.wait_until(
        lambda: shows_ticket(fe, "queue", TITLE),
        message="the queued order to appear",
    )
    fe.click(f"queue_title_{order_id}")
    fe.click("reject_btn")

    harness.wait_until(
        lambda: fe.user_data(f"complete_lamp_{order_id}") == wire.STATUS_CANCELLED,
        message="the rejected order to show cancelled in complete",
    )
    assert not shows_ticket(fe, "queue", TITLE)
    assert shows_ticket(fe, "complete", TITLE)
    reports = [fields for _id, fields in read_stream(wire.CLOUDFINISHED_STREAM)]
    assert reports[-1]["status"] == wire.STATUS_CANCELLED
    assert reports[-1]["agent_id"] == ""


@pytest.mark.canvas
def test_abort_files_a_running_agent_as_failed(
    harness, redis_client, read_stream
) -> None:
    import dearpygui.dearpygui as dpg
    from cloud_factory_frontend.app import list_completed_orders

    order_id = store_order(redis_client)
    agent_id = seed_run(redis_client, order_id=order_id)
    fe = harness.drop("CursorCloudFactory")

    harness.wait_until(
        lambda: shows_ticket(fe, "live", TITLE),
        message="the live agent to appear",
    )
    fe.click(f"live_title_{agent_id}")
    fe.click("abort_btn")

    harness.wait_until(
        lambda: ticket_labels(fe, "live") == [],
        message="the aborted agent to leave the running column",
    )
    assert shows_ticket(fe, "complete", TITLE)
    assert fe.user_data(f"complete_lamp_{order_id}") == wire.STATUS_ERROR
    lamp_tip = fe.tag(f"complete_lamp_dl_{order_id}") + "::hover::tip"
    tip_lines = dpg.get_item_children(lamp_tip, 1) or []
    assert tip_lines and dpg.get_value(tip_lines[0]) == "failed"
    assert any(
        row["order_id"] == order_id and row["status"] == wire.STATUS_ERROR
        for row in list_completed_orders(fe.tag_prefix)
    )
    reports = [fields for _id, fields in read_stream(wire.CLOUDFINISHED_STREAM)]
    assert reports[-1]["status"] == wire.STATUS_ERROR
    assert reports[-1]["agent_id"] == agent_id


@pytest.mark.canvas
def test_public_api_lists_and_removes_by_id(harness, redis_client, read_stream) -> None:
    from cloud_factory_frontend.app import (
        abort_cloud_agent,
        list_queued_orders,
        list_running_cloud_agents,
        remove_queued_order,
    )

    queued_id = store_order(redis_client, title="queued-ticket")
    live_id = seed_run(redis_client, title="running-ticket")
    fe = harness.drop("CursorCloudFactory")

    harness.wait_until(
        lambda: any(row["order_id"] == queued_id for row in list_queued_orders(fe.tag_prefix)),
        message="LIST_QUEUED_ORDERS to include the seeded order",
    )
    harness.wait_until(
        lambda: any(
            row["agent_id"] == live_id for row in list_running_cloud_agents(fe.tag_prefix)
        ),
        message="LIST_RUNNING_CLOUD_AGENTS to include the seeded agent",
    )

    assert remove_queued_order(fe.tag_prefix, queued_id) is True
    assert abort_cloud_agent(fe.tag_prefix, live_id) is True
    reports = [fields for _id, fields in read_stream(wire.CLOUDFINISHED_STREAM)]
    assert any(
        item["order_id"] == queued_id
        and item["status"] == wire.STATUS_CANCELLED
        and item["agent_id"] == ""
        for item in reports
    )
    assert any(
        item["agent_id"] == live_id and item["status"] == wire.STATUS_ERROR
        for item in reports
    )


@pytest.mark.canvas
def test_dismiss_removes_a_completed_order_from_the_column(
    harness, redis_client, read_stream, monkeypatch
) -> None:
    """Dismiss drops the selected ticket. It does not write CLOUDFINISHED."""
    import dearpygui.dearpygui as dpg
    from cloud_factory_frontend.app import (
        _LIVE,
        dismiss_completed_order,
        list_completed_orders,
    )
    from samdesk_contracts.chrome import STATUS_FAIL, STATUS_OK

    finished_id = store_order(redis_client, title="shipped ticket")
    failed_id = store_order(redis_client, title="failed ticket")
    wire.publish_finished(
        redis_client,
        wire.cloudfinished_fields(
            order_id=finished_id,
            status=wire.STATUS_FINISHED,
            agent_id="bc-done01",
            pr_url="https://github.com/acme/widgets/pull/3",
        ),
        stream=False,
    )
    wire.publish_finished(
        redis_client,
        wire.cloudfinished_fields(
            order_id=failed_id,
            status=wire.STATUS_ERROR,
            agent_id="bc-fail01",
        ),
    )
    fe = harness.drop("CursorCloudFactory")

    harness.wait_until(
        lambda: shows_ticket(fe, "complete", "shipped ticket")
        and shows_ticket(fe, "complete", "failed ticket"),
        message="finished and failed orders to appear in complete",
    )
    assert not shows_ticket(fe, "queue", "shipped ticket")
    assert not shows_ticket(fe, "queue", "failed ticket")
    assert _rgb(
        dpg.get_item_configuration(fe.tag(f"complete_lamp_{finished_id}")).get("fill")
    ) == STATUS_OK[:3]
    assert _rgb(
        dpg.get_item_configuration(fe.tag(f"complete_lamp_{failed_id}")).get("fill")
    ) == STATUS_FAIL[:3]

    opened: list[str] = []
    monkeypatch.setattr("cloud_factory_frontend.app._launch_browser", opened.append)
    before = [fields for _id, fields in read_stream(wire.CLOUDFINISHED_STREAM)]
    fe.click(f"complete_title_{finished_id}")
    assert opened == ["https://github.com/acme/widgets/pull/3"]
    fe.click("dismiss_btn")
    harness.wait_until(
        lambda: not shows_ticket(fe, "complete", "shipped ticket"),
        message="dismiss to remove the selected completed order",
    )
    assert shows_ticket(fe, "complete", "failed ticket")
    assert all(row["order_id"] != finished_id for row in list_completed_orders(fe.tag_prefix))

    assert dismiss_completed_order(fe.tag_prefix, failed_id) is True
    assert dismiss_completed_order(fe.tag_prefix, failed_id) is False
    harness.wait_until(
        lambda: ticket_labels(fe, "complete") == [],
        message="the failed order to leave complete",
    )
    after = [fields for _id, fields in read_stream(wire.CLOUDFINISHED_STREAM)]
    assert after == before
    assert redis_client.hget(wire.cloudsettled_key(finished_id), "status") == wire.STATUS_FINISHED
    assert redis_client.hget(wire.cloudsettled_key(failed_id), "status") == wire.STATUS_ERROR

    _LIVE[fe.tag_prefix]._poll(force=True)
    assert ticket_labels(fe, "complete") == []
    assert not shows_ticket(fe, "queue", "shipped ticket")
    assert not shows_ticket(fe, "queue", "failed ticket")


@pytest.mark.canvas
def test_pressing_a_successful_completed_ticket_opens_its_pull_request(
    harness, redis_client, monkeypatch
) -> None:
    """A finished pull opens in the browser. Anything else stays closed."""
    import dearpygui.dearpygui as dpg
    from cloud_factory_frontend.app import _open_pull_request

    opened: list[str] = []
    monkeypatch.setattr("cloud_factory_frontend.app._launch_browser", opened.append)
    shipped = "https://github.com/acme/widgets/pull/3"
    handoff = "https://github.com/acme/widgets/pull/11"
    assert _open_pull_request("javascript:alert(1)") is False
    assert _open_pull_request("https://user:tok@github.com/acme/widgets/pull/1") is False
    assert _open_pull_request("") is False
    assert opened == []
    assert _open_pull_request(shipped) is True
    assert opened == [shipped]
    opened.clear()

    shipped_id = store_order(redis_client, title="shipped ticket")
    failed_id = store_order(redis_client, title="failed ticket")
    cancelled_id = store_order(redis_client, title="cancelled ticket")
    blank_id = store_order(redis_client, title="nameless ticket")
    script_id = store_order(redis_client, title="script ticket")
    queued_id = store_order(redis_client, title="queued ticket")
    handoff_id = store_order(redis_client, title="handoff ticket")
    wire.publish_finished(
        redis_client,
        wire.cloudfinished_fields(
            order_id=shipped_id,
            status=wire.STATUS_FINISHED,
            agent_id="bc-ship01",
            pr_url=shipped,
        ),
        stream=False,
    )
    wire.publish_finished(
        redis_client,
        wire.cloudfinished_fields(
            order_id=failed_id,
            status=wire.STATUS_ERROR,
            agent_id="bc-fail01",
            pr_url="https://github.com/acme/widgets/pull/4",
        ),
        stream=False,
    )
    wire.publish_finished(
        redis_client,
        wire.cloudfinished_fields(
            order_id=cancelled_id,
            status=wire.STATUS_CANCELLED,
            agent_id="bc-stop01",
        ),
        stream=False,
    )
    wire.publish_finished(
        redis_client,
        wire.cloudfinished_fields(
            order_id=blank_id,
            status=wire.STATUS_FINISHED,
            agent_id="bc-blank01",
        ),
        stream=False,
    )
    wire.publish_finished(
        redis_client,
        wire.cloudfinished_fields(
            order_id=script_id,
            status=wire.STATUS_FINISHED,
            agent_id="bc-script01",
            pr_url="javascript:alert(1)",
        ),
        stream=False,
    )
    seed_run(
        redis_client,
        agent_id="bc-hand01",
        order_id=handoff_id,
        title="handoff ticket",
        pr_url=handoff,
    )
    fe = harness.drop("CursorCloudFactory")
    harness.wait_until(
        lambda: shows_ticket(fe, "complete", "shipped ticket")
        and shows_ticket(fe, "complete", "failed ticket")
        and shows_ticket(fe, "complete", "cancelled ticket")
        and shows_ticket(fe, "complete", "nameless ticket")
        and shows_ticket(fe, "complete", "script ticket")
        and shows_ticket(fe, "complete", "handoff ticket")
        and shows_ticket(fe, "queue", "queued ticket"),
        message="completed orders and the queued order to appear",
    )
    assert not shows_ticket(fe, "queue", "handoff ticket")

    def hover(suffix: str) -> str:
        kids = dpg.get_item_children(f"{fe.tag(suffix)}::tip", 1) or []
        return "" if not kids else str(dpg.get_value(kids[0]) or "")

    assert "open pull request" in hover(f"complete_title_{shipped_id}")
    assert "open pull request" not in hover(f"complete_title_{failed_id}")

    for order_id in (failed_id, cancelled_id, blank_id, script_id):
        fe.click(f"complete_title_{order_id}")
    fe.click(f"queue_title_{queued_id}")
    assert opened == [], "only a successful pull opens a browser"
    fe.click(f"complete_title_{shipped_id}")
    fe.click(f"complete_title_{handoff_id}")
    assert opened == [shipped, handoff]
    fe.click(f"complete_title_{shipped_id}")
    assert opened == [shipped, handoff, shipped]


# --- live transcript -------------------------------------------------------


def _assistant(text: str):
    from types import SimpleNamespace

    return SimpleNamespace(
        type="assistant",
        message=SimpleNamespace(content=(SimpleNamespace(text=text),)),
    )


def _status(status: str):
    from types import SimpleNamespace

    return SimpleNamespace(type="status", status=status, message="")


def _wait_until(predicate, timeout: float = 3.0, detail: str = "") -> None:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(detail or "condition was not met in time")


class _LogLines:
    def __init__(self) -> None:
        import logging

        self.lines: list[str] = []
        self._logger = logging.getLogger("CursorCloudFactory.runtime")
        self._level = self._logger.level
        self._logger.setLevel(logging.INFO)
        self._handler = logging.Handler()
        self._handler.setLevel(logging.INFO)
        self._handler.emit = lambda record: self.lines.append(record.getMessage())  # type: ignore[method-assign]
        self._logger.addHandler(self._handler)

    def close(self) -> None:
        self._logger.removeHandler(self._handler)
        self._logger.setLevel(self._level)

    def kinds(self) -> set[str]:
        """The kind word of each ``<suffix> <kind> <text>`` session line."""
        return {line.split()[1] for line in self.lines if len(line.split()) > 1}


class _TraceRecorder:
    """Stands in for ``TraceFile``: keeps each run's records and AGENTLOG lines."""

    def __init__(self) -> None:
        self.records: list[dict] = []
        self.lines: list[str] = []

    def open(self, agent_id: str, *, graph: str = "", issue: str = "", client=None):
        return _RecordedTrace(self, agent_id)

    def texts(self, kind: str, agent_id: str | None = None) -> list[str]:
        return [
            str(record.get("text") or "")
            for record in list(self.records)
            if record["kind"] == kind
            and (agent_id is None or record["agent_id"] == agent_id)
        ]


class _RecordedTrace:
    def __init__(self, recorder: _TraceRecorder, agent_id: str) -> None:
        from pathlib import Path

        self._recorder = recorder
        self.agent_id = agent_id
        self.path = Path(f"{agent_id}.jsonl")

    def write(self, kind: str, /, **fields) -> None:
        self._recorder.records.append({**fields, "kind": kind, "agent_id": self.agent_id})

    def log(self, line: str, *, level: str = "INFO") -> None:
        self._recorder.lines.append(line)


def _record_traces(monkeypatch: pytest.MonkeyPatch) -> _TraceRecorder:
    from CloudFactoryManager import runtime as runtime_module

    recorder = _TraceRecorder()
    monkeypatch.setattr(runtime_module, "TraceFile", recorder)
    return recorder


class _Opts:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs


class _ScriptedClient:
    """Stand-in for the SDK bridge. ``run_for`` builds the Send handle."""

    def __init__(self, run_for) -> None:
        self._run_for = run_for
        self.agents = self
        self.made: list[Any] = []
        self.listed: list[tuple[str, str | None]] = []
        self.usage_calls: list[str | None] = []
        self.usage_error = False
        self.usage = None
        self.observed: list[tuple[str, str | None]] = []
        self._replayed = False

    async def list_repositories(self, api_key=None):
        return [REPO_URL]

    async def create(self, **_kwargs):
        agent_id = f"bc-stream{len(self.made) + 1:02d}"
        run = self._run_for(agent_id)
        agent = _ScriptedAgent(self, agent_id, run)
        self.made.append(agent)
        return agent

    async def resume(self, agent_id, _options=None):
        return _ScriptedAgent(self, agent_id, None)

    async def list_runs(self, agent_id, *, runtime=None, api_key=None, **_kwargs):
        self.listed.append((agent_id, runtime))
        from types import SimpleNamespace

        return [
            SimpleNamespace(id="run-1", created_at="1", status="running", git=None)
        ]

    def observe_run(self, run_id, after_offset=None):
        self.observed.append((run_id, after_offset))
        # A cold bridge ObserveRun misses until list_runs(runtime="cloud")
        # has registered the run. Capture that at call time.
        registered = bool(self.listed)

        async def _gen():
            from types import SimpleNamespace

            if not registered:
                raise RuntimeError(f"Run {run_id} not found")
            if not self._replayed:
                self._replayed = True
                yield SimpleNamespace(offset="1", sdk_message=_assistant("replayed turn"))
                yield SimpleNamespace(offset="2", sdk_message=_status("RUNNING"))
            import asyncio

            while True:
                await asyncio.sleep(0.05)

        return _gen()


class _ScriptedAgent:
    def __init__(self, client: _ScriptedClient, agent_id: str, run: Any) -> None:
        self.client = client
        self.agent_id = agent_id
        self._run = run

    async def send(self, _message):
        return self._run

    async def get_usage(self, run_id=None):
        self.client.usage_calls.append(run_id)
        if self.client.usage_error:
            raise RuntimeError("cost not ready")
        return self.client.usage


def _install_runtime(monkeypatch: pytest.MonkeyPatch, runtime, run_for) -> _ScriptedClient:
    client = _ScriptedClient(run_for)

    async def _client():
        return client

    _remote_has(monkeypatch, "dev")
    monkeypatch.setattr(runtime, "_options_cls", lambda: _Opts)
    monkeypatch.setattr(runtime, "_ensure_client", _client)
    return client


def _launch_now(runtime, order: dict):
    """``launch`` must return while the Send stream is still open."""
    import threading

    box: dict = {}

    def _call() -> None:
        try:
            box["handle"] = runtime.launch(order)
        except Exception as exc:  # noqa: BLE001 — the assertion reports it
            box["exc"] = exc

    thread = threading.Thread(target=_call)
    thread.start()
    thread.join(3)
    assert not thread.is_alive(), "launch() waited on the Send stream"
    if "exc" in box:
        raise box["exc"]
    return box["handle"]


def _order() -> dict:
    return {
        "repo_url": REPO_URL,
        "instructions": INSTRUCTIONS,
        "title": TITLE,
        "model": "auto",
    }


def test_launch_returns_while_the_send_stream_is_still_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Status and usage lines are logged without waiting out the run.

    Assistant text, thinking, and tool calls are dialogue: they reach the
    trace, not the session log or ``AGENTLOG``.
    """
    import threading
    from types import SimpleNamespace

    from CloudFactoryManager.runtime import CursorCloudFactory
    from CloudFactoryManager.transcript import agent_suffix

    long_id = "bc-12345678-aaaa-bbbb-cccc-ddddeeee1234"
    assert agent_suffix(long_id) == long_id[-8:]
    assert agent_suffix("bc-stream01") == "bc-stream01"

    holds: list[threading.Event] = []

    def run_for(_agent_id: str):
        hold = threading.Event()
        holds.append(hold)

        async def _gen():
            yield _assistant("line one\nline two")
            yield SimpleNamespace(type="thinking", text="SECRET_THOUGHT")
            yield SimpleNamespace(
                type="tool_call",
                name="Shell",
                status="completed",
                args="SECRET_ARGS",
                result="SECRET_RESULT",
            )
            yield SimpleNamespace(type="status", status="running", message="working")
            yield SimpleNamespace(
                type="usage",
                usage=SimpleNamespace(
                    input_tokens=3,
                    output_tokens=1,
                    cache_read_tokens=0,
                    cache_write_tokens=0,
                    total_tokens=4,
                ),
            )
            yield SimpleNamespace(
                type="usage",
                usage=SimpleNamespace(
                    input_tokens=2,
                    output_tokens=2,
                    cache_read_tokens=1,
                    cache_write_tokens=1,
                    total_tokens=6,
                ),
            )
            while not hold.is_set():
                import asyncio

                await asyncio.sleep(0.01)

        class _Run:
            def __init__(self) -> None:
                self.id = "run-open"

            def stream(self):
                return _gen()

        return _Run()

    logs = _LogLines()
    traces = _record_traces(monkeypatch)
    runtime = CursorCloudFactory(api_key="key")
    _install_runtime(monkeypatch, runtime, run_for)
    try:
        first = _launch_now(runtime, _order())
        second = _launch_now(runtime, _order())
        assert first.run_key == "bc-stream01"
        assert second.run_key == "bc-stream02"
        assert first.run_id == "run-open"

        usage = "usage input=5 output=3 cache_read=1 cache_write=1 total=10"

        def _logged() -> bool:
            text = "\n".join(logs.lines)
            return f"bc-stream01 {usage}" in text and f"bc-stream02 {usage}" in text

        _wait_until(_logged, detail="\n".join(logs.lines))
        joined = "\n".join(logs.lines)
        assert "bc-stream01 status running working" in joined
        assert {"assistant", "tool", "thinking"}.isdisjoint(logs.kinds())
        assert {line.split()[0] for line in traces.lines} == {"status", "usage"}
        for secret in ("line one", "SECRET_ARGS", "SECRET_RESULT", "SECRET_THOUGHT"):
            assert secret not in joined
            assert not any(secret in line for line in traces.lines)
        for agent_id in ("bc-stream01", "bc-stream02"):
            assert traces.texts("assistant", agent_id) == ["line one\nline two"]
            assert traces.texts("thinking", agent_id) == ["SECRET_THOUGHT"]
            assert [
                record["kind"]
                for record in traces.records
                if record["agent_id"] == agent_id
            ].count("tool_call") == 1
        assert not runtime._follows[first.run_key].done()
        assert not runtime._follows[second.run_key].done()
        assert set(runtime._follows) == {"bc-stream01", "bc-stream02"}
    finally:
        for hold in holds:
            hold.set()
        runtime.close()
        logs.close()


def _manager_for(redis_client, runtime):
    from CloudFactoryManager.manager import CloudFactoryManager

    manager = CloudFactoryManager(
        redis=redis_client,
        runtime=runtime,
        sink_id=TEST_SINK_ID,
        run_poll_interval=0.0,
        retry_delay=0.0,
    )
    manager.ensure_listen()
    return manager


def test_stream_end_after_a_pr_does_not_emit_cloudfinished(
    monkeypatch: pytest.MonkeyPatch, redis_client, read_stream
) -> None:
    import threading
    from types import SimpleNamespace

    from CloudFactoryManager.runtime import CursorCloudFactory

    hold = threading.Event()
    run_box: dict = {}

    def run_for(_agent_id: str):
        async def _gen():
            yield SimpleNamespace(offset="3", sdk_message=_assistant("pushed the branch"))
            yield SimpleNamespace(offset="4", sdk_message=_status("RUNNING"))
            while not hold.is_set():
                import asyncio

                await asyncio.sleep(0.01)

        class _Run:
            def __init__(self) -> None:
                self.id = "run-pr"

            def events(self):
                return _gen()

        run_box["run"] = _Run()
        return run_box["run"]

    logs = _LogLines()
    traces = _record_traces(monkeypatch)
    runtime = CursorCloudFactory(api_key="key")
    runtime.transcript_poll_sec = 0.02
    runtime.transcript_retry_sec = 0.02
    client = _install_runtime(monkeypatch, runtime, run_for)
    client.usage = SimpleNamespace(
        cost=SimpleNamespace(raw_cost_cents=12.5, charged_cents=9.0)
    )
    manager = _manager_for(redis_client, runtime)
    try:
        place_order(redis_client)
        assert manager.poll_orders() == 1
        agent_id = client.made[0].agent_id
        _wait_until(
            lambda: f"{agent_id} status RUNNING" in logs.lines,
            detail="\n".join(logs.lines),
        )
        assert traces.texts("assistant", agent_id) == ["pushed the branch"]
        assert not any("pushed the branch" in line for line in logs.lines)
        redis_client.hset(wire.cloudrun_key(agent_id), "pr_url", "https://github.com/acme/widgets/pull/9")
        hold.set()
        task = runtime._follows[agent_id]
        _wait_until(task.done, detail="\n".join(logs.lines))
        assert task.exception() is None
        joined = "\n".join(logs.lines)
        assert "raw_cost_cents=12.5" in joined
        assert "charged_cents=9" in joined
        assert client.usage_calls == ["run-pr"]
        assert finished(read_stream) == []
        assert manager.poll_runs(force=True) == 0
        assert finished(read_stream) == []
        stored = runs_on(redis_client)[agent_id]
        assert stored["status"] == wire.STATUS_RUNNING
        assert stored["pr_url"] == "https://github.com/acme/widgets/pull/9"
    finally:
        hold.set()
        runtime.close()
        logs.close()


def test_a_stream_exception_leaves_the_run_for_list_runs(
    monkeypatch: pytest.MonkeyPatch, redis_client, read_stream
) -> None:
    from types import SimpleNamespace

    from CloudFactoryManager.runtime import CursorCloudFactory

    run_box: dict = {}

    def run_for(_agent_id: str):
        class _Run:
            def __init__(self) -> None:
                self.id = "run-err"
                self.observed: list[str | None] = []
                self.polled = 0

            def events(self):
                async def _gen():
                    yield SimpleNamespace(offset="9", sdk_message=_assistant("partial"))
                    raise RuntimeError("stream dropped")

                return _gen()

            def observe(self, *, after_offset=None):
                self.observed.append(after_offset)

                async def _gen():
                    raise RuntimeError(f"Run {self.id} not found")
                    yield None

                return _gen()

            async def conversation(self):
                self.polled += 1
                steps = [
                    SimpleNamespace(
                        type="assistantMessage",
                        message=SimpleNamespace(text="from the poll"),
                    )
                ]
                if self.polled >= 2:
                    steps.append(
                        SimpleNamespace(
                            type="assistantMessage",
                            message=SimpleNamespace(text="grew the turn"),
                        )
                    )
                return [
                    SimpleNamespace(
                        type="agentConversationTurn",
                        turn=SimpleNamespace(steps=tuple(steps)),
                    )
                ]

        run_box["run"] = _Run()
        return run_box["run"]

    logs = _LogLines()
    traces = _record_traces(monkeypatch)
    runtime = CursorCloudFactory(api_key="key")
    runtime.transcript_poll_sec = 0.02
    runtime.transcript_retry_sec = 0.02
    client = _install_runtime(monkeypatch, runtime, run_for)
    client.usage_error = True
    manager = _manager_for(redis_client, runtime)

    def _polled() -> list[str]:
        return [
            str(record.get("text"))
            for record in list(traces.records)
            if record["agent_id"] == agent_id
            and record["kind"] == "assistant"
            and record.get("source") == "conversation"
        ]

    try:
        place_order(redis_client)
        assert manager.poll_orders() == 1
        agent_id = client.made[0].agent_id
        _wait_until(
            lambda: "from the poll" in _polled(),
            detail="\n".join(logs.lines),
        )
        joined = "\n".join(logs.lines)
        assert f"{agent_id} conversation a few seconds behind" in logs.lines
        assert "stream dropped" in joined
        assert "replay" not in joined
        assert run_box["run"].observed == ["9"]
        assert traces.texts("assistant", agent_id)[0] == "partial"
        assert "assistant" not in logs.kinds()
        assert client.usage_calls == []
        stored = runs_on(redis_client)[agent_id]
        assert stored["status"] == wire.STATUS_RUNNING
        assert stored["pr_url"] == ""
        assert finished(read_stream) == []
        assert manager.poll_runs(force=True) == 0
        assert finished(read_stream) == []
        assert runs_on(redis_client)[agent_id]["status"] == wire.STATUS_RUNNING
        # The follow lists cloud runs before ObserveRun; poll lists them again.
        assert client.listed == [(agent_id, "cloud"), (agent_id, "cloud")]
        _wait_until(
            lambda: "grew the turn" in _polled(),
            detail="\n".join(logs.lines),
        )
        assert _polled().count("from the poll") == 1
        assert _polled().count("grew the turn") == 1
        assert not any("from the poll" in line for line in logs.lines + traces.lines)
    finally:
        runtime.close()
        logs.close()


def test_a_missing_cost_on_handoff_is_a_blank_line(
    monkeypatch: pytest.MonkeyPatch, redis_client, read_stream
) -> None:
    import threading
    from types import SimpleNamespace

    from CloudFactoryManager.runtime import CursorCloudFactory

    hold = threading.Event()

    def run_for(_agent_id: str):
        async def _gen():
            yield SimpleNamespace(offset="1", sdk_message=_assistant("done enough"))
            yield SimpleNamespace(offset="2", sdk_message=_status("RUNNING"))
            while not hold.is_set():
                import asyncio

                await asyncio.sleep(0.01)

        class _Run:
            def __init__(self) -> None:
                self.id = "run-cost"

            def events(self):
                return _gen()

        return _Run()

    logs = _LogLines()
    runtime = CursorCloudFactory(api_key="key")
    client = _install_runtime(monkeypatch, runtime, run_for)
    client.usage_error = True
    manager = _manager_for(redis_client, runtime)
    try:
        place_order(redis_client)
        assert manager.poll_orders() == 1
        agent_id = client.made[0].agent_id
        _wait_until(
            lambda: f"{agent_id} status RUNNING" in logs.lines,
            detail="\n".join(logs.lines),
        )
        redis_client.hset(
            wire.cloudrun_key(agent_id),
            "pr_url",
            "https://github.com/acme/widgets/pull/4",
        )
        hold.set()
        task = runtime._follows[agent_id]
        _wait_until(task.done, detail="\n".join(logs.lines))
        assert task.exception() is None
        assert f"{agent_id} cost" in logs.lines
        assert not any("raw_cost_cents" in line for line in logs.lines)
        assert finished(read_stream) == []
    finally:
        hold.set()
        runtime.close()
        logs.close()


def test_a_restart_replays_an_open_run(
    monkeypatch: pytest.MonkeyPatch, redis_client, read_stream
) -> None:
    from CloudFactoryManager.runtime import CursorCloudFactory

    logs = _LogLines()
    traces = _record_traces(monkeypatch)
    runtime = CursorCloudFactory(api_key="key")
    runtime.transcript_retry_sec = 0.02
    client = _install_runtime(monkeypatch, runtime, lambda _agent_id: None)
    manager = _manager_for(redis_client, runtime)
    agent_id = seed_run(redis_client, run_id="run-restart")
    try:
        assert manager.poll_runs(force=True) == 0
        _wait_until(
            lambda: f"{agent_id} replay" in logs.lines
            and traces.texts("assistant", agent_id) == ["replayed turn"],
            detail="\n".join(logs.lines),
        )
        assert not any("replayed turn" in line for line in logs.lines)
        assert client.observed == [("run-restart", None)]
        assert finished(read_stream) == []
        assert runs_on(redis_client)[agent_id]["status"] == wire.STATUS_RUNNING
        # Prime inside the follow, then the status poll's own list_runs.
        assert client.listed == [(agent_id, "cloud"), (agent_id, "cloud")]
        # The resume cursor lives on the task. A second pass must not start another.
        assert len(runtime._follows) == 1
        manager.poll_runs(force=True)
        assert len(runtime._follows) == 1
        assert not runtime._follows[agent_id].done()
    finally:
        runtime.close()
        logs.close()


def test_run_not_found_matches_a_bridge_registry_miss() -> None:
    from CloudFactoryManager.transcript import _run_not_found

    class _Coded(Exception):
        def __init__(self, code: str, message: str) -> None:
            super().__init__(message)
            self.code = code

    assert _run_not_found(RuntimeError("Run run-1 not found"))
    assert _run_not_found(RuntimeError("not_found: Unknown run: run-1"))
    assert _run_not_found(_Coded("not_found", "Run run-1"))
    assert not _run_not_found(RuntimeError("stream dropped"))
    assert not _run_not_found(
        RuntimeError("Cloud ListAgentMessages is not supported by @cursor/sdk yet")
    )


def test_installed_sdk_messages_keep_dialogue_out_of_the_session_log() -> None:
    """The shapes ``cursor_sdk`` 1.0.32 actually yields, not a lookalike."""
    pytest.importorskip("cursor_sdk")
    from cursor_sdk.types import (
        SDKAssistantMessage,
        SDKAssistantMessageContent,
        SDKToolUseMessage,
        SDKUsageMessage,
        TextBlock,
        TokenUsage,
    )

    from CloudFactoryManager.transcript import Transcript

    logs = _LogLines()
    traces = _TraceRecorder()
    try:
        follower = Transcript(object(), "bc-stream01", "run-1", traces.open("bc-stream01"))
        follower._log_message(
            SDKAssistantMessage(
                type="assistant",
                agent_id="bc-stream01",
                run_id="run-1",
                message=SDKAssistantMessageContent(
                    content=(TextBlock(type="text", text="sdk hello"),)
                ),
            )
        )
        follower._log_message(
            SDKToolUseMessage(
                type="tool_call",
                agent_id="bc-stream01",
                run_id="run-1",
                call_id="call-1",
                name="Shell",
                status="completed",
                args={"command": "SECRET_ARGS"},
                result={"stdout": "SECRET_RESULT"},
            )
        )
        follower._log_message(
            SDKUsageMessage(
                type="usage",
                agent_id="bc-stream01",
                run_id="run-1",
                usage=TokenUsage(
                    input_tokens=1,
                    output_tokens=2,
                    cache_read_tokens=3,
                    cache_write_tokens=4,
                    total_tokens=10,
                ),
            )
        )
        follower._flush_block()
        joined = "\n".join(logs.lines + traces.lines)
        assert logs.lines == [
            "bc-stream01 usage input=1 output=2 cache_read=3 cache_write=4 total=10"
        ]
        assert traces.lines == ["usage input=1 output=2 cache_read=3 cache_write=4 total=10"]
        assert "sdk hello" not in joined
        assert "SECRET_ARGS" not in joined
        assert "SECRET_RESULT" not in joined
        assert traces.texts("assistant") == ["sdk hello"]
        (tool,) = [record for record in traces.records if record["kind"] == "tool_call"]
        assert tool["name"] == "Shell"
        assert tool["args"] == {"command": "SECRET_ARGS"}
        assert tool["result"] == {"stdout": "SECRET_RESULT"}
    finally:
        logs.close()


def test_launch_bridge_disables_only_the_stream_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """cursor-sdk 1.0.32's launch_bridge has no stream_timeout parameter."""
    import asyncio
    import sys
    import types

    from CloudFactoryManager.runtime import CursorCloudFactory

    captured: dict = {}

    class _Transport:
        def __init__(self) -> None:
            self.stream_timeout = 600.0

    class _Client:
        def __init__(self) -> None:
            self._transport = _Transport()

    class _AsyncClient:
        @classmethod
        async def launch_bridge(cls, command=None, *, workspace=None, **kwargs):
            captured["workspace"] = workspace
            captured["kwargs"] = dict(kwargs)
            return _Client()

    package = types.ModuleType("cursor_sdk")
    package.__path__ = []  # type: ignore[attr-defined]
    submodule = types.ModuleType("cursor_sdk.asyncio")
    submodule.AsyncClient = _AsyncClient
    monkeypatch.setitem(sys.modules, "cursor_sdk", package)
    monkeypatch.setitem(sys.modules, "cursor_sdk.asyncio", submodule)

    runtime = CursorCloudFactory(api_key="key")
    client = asyncio.run(runtime._ensure_client())
    assert captured["kwargs"] == {}
    assert client._transport.stream_timeout is None

    named: dict = {}

    class _Named:
        @classmethod
        async def launch_bridge(cls, *, workspace=None, stream_timeout=600.0):
            named["stream_timeout"] = stream_timeout
            client = _Client()
            client._transport.stream_timeout = 600.0 if stream_timeout is None else stream_timeout
            return client

    submodule.AsyncClient = _Named
    runtime._client = None
    bridged = asyncio.run(runtime._ensure_client())
    assert named["stream_timeout"] is None
    assert bridged._transport.stream_timeout is None
