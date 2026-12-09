"""The dispatch path's lock-in fixes: orders are not lost, relaunched, or doubled.

One test or two per fix. Everything runs against a throwaway Redis and fakes;
nothing here calls GitHub or Cursor.

1. Silent order loss: ``WorkUndelivered``, listener reconnect, the no-TASK
   fault, the claim window.
2. Remote recovery reads ``CLOUDQUEUE`` only.
3. A failed cancel keeps the run and is retried.
4. Test Dispatcher does not launch the same pull and skill twice.
5. ``fixes_pr`` names a fix whatever its branch is called.
6. SDK calls time out.
7. One bridge, however many callers.
8. A poll loop outlives an unexpected error.
9. Shutdown closes Redis.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import TEST_INPUT_ID
from samdesk_contracts import AgentRunError, AgentStartupError, RunHandle, RunStatus
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import remote as remote_wire
from samdesk_contracts.wire import work as work_wire
from samdesk_ui import cables as ui_cables
from samdesk_contracts.wire.signal import FieldInbox

REPO_URL = "https://github.com/acme/widgets"
INPUT = "remote-sink"
STAGE = "stage-1"
SWITCH = "switch-1"
FACTORY = "factory-1"


def _contract(**extra: Any) -> dict[str, Any]:
    contract: dict[str, Any] = {
        "repo_url": REPO_URL,
        "title": "Document the frame pump",
        "instructions": "Explain the reset.",
    }
    contract.update(extra)
    return contract


def _wait(check, *, timeout: float = 5.0, message: str = "the condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {message}")


@pytest.fixture
def dpg_context():
    import dearpygui.dearpygui as dpg

    dpg.create_context()
    try:
        yield dpg
    finally:
        dpg.destroy_context()


class _Recorder:
    """A Redis stand-in that only notes that it was closed."""

    def __init__(self) -> None:
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


# --- 1c. WorkUndelivered -----------------------------------------------------


@pytest.mark.redis
def test_a_dispatch_nobody_hears_raises_and_keeps_the_hash(redis_client) -> None:
    order_id = work_wire.new_order_id()
    with pytest.raises(work_wire.WorkUndelivered) as caught:
        work_wire.dispatch_work(
            redis_client, "nobody-home", _contract(order_id=order_id)
        )
    assert isinstance(caught.value, work_wire.WorkUnrouted)  # old handlers still catch it
    assert caught.value.order_id == order_id
    assert caught.value.input_id == "nobody-home"
    assert "nobody-home" in str(caught.value)
    # The hash is the only record of what was lost; it never starts work itself.
    assert redis_client.hget(work_wire.work_key(order_id), "title")


@pytest.mark.redis
def test_a_dispatch_to_a_listener_still_returns_the_order_id(redis_client) -> None:
    inbox = FieldInbox(redis_client, work_wire.work_channel("heard"))
    inbox.listen()
    try:
        order_id = work_wire.dispatch_work(redis_client, "heard", _contract())
        assert inbox.drain(timeout=1.0) == [{"key": work_wire.work_key(order_id)}]
    finally:
        inbox.close()


@pytest.mark.redis
def test_one_dead_input_does_not_strand_the_others(redis_client, monkeypatch) -> None:
    inputs = [
        {"input_id": "dead", "graphtype": "cloud"},
        {"input_id": "alive", "graphtype": "cloud"},
    ]
    monkeypatch.setattr(
        "samdesk_ui.cables.connected_addressed_inputs",
        lambda _tag, _pin: inputs,
    )
    inbox = FieldInbox(redis_client, work_wire.work_channel("alive"))
    inbox.listen()
    try:
        with pytest.raises(work_wire.WorkUndelivered) as caught:
            ui_cables.dispatch_to_connected_inputs(redis_client, "gate", _contract())
        assert caught.value.input_id == "dead"
        assert len(caught.value.delivered) == 1  # the live input still got its order
        delivered = inbox.drain(timeout=1.0)
        assert [fields["key"] for fields in delivered] == [
            work_wire.work_key(caught.value.delivered[0])
        ]
    finally:
        inbox.close()


# --- 1a, 1b, 9. TaskStage and Switch listeners ---------------------------------


class _Errors:
    """Collects ``log_fe_error`` calls a node makes."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def __call__(self, _node: str, message: str, _exc=None, **_kw: Any) -> None:
        self.messages.append(message)


@pytest.fixture
def stage(offline_preview, redis_client, monkeypatch):
    import task_stage_app as app

    monkeypatch.setattr(app, "LISTEN_RETRY_SEC", 0.05)
    monkeypatch.setattr(app, "LISTEN_RETRY_MAX_SEC", 0.1)
    errors = _Errors()
    monkeypatch.setattr(app, "log_fe_error", errors)
    monkeypatch.setattr(app, "clear_fe_error", lambda *_a, **_k: None)
    inputs = [{"input_id": FACTORY, "graphtype": "cloud"}]
    monkeypatch.setattr(app, "connected_addressed_inputs", lambda _tag, _pin: list(inputs))
    monkeypatch.setattr(app, "connected_model", lambda _tag: "grok")
    node = app.TaskStage()
    node._member_id = STAGE
    # These lock-in checks are the uncabled stage: an order goes out on arrival.
    node._when_cabled = False
    node._start()
    assert node.ensure_listen(5.0)
    node.errors = errors
    node.inputs = inputs
    try:
        yield node
    finally:
        node.shutdown()


@pytest.fixture
def factory_inbox(redis_client):
    inbox = FieldInbox(redis_client, work_wire.work_channel(FACTORY))
    inbox.listen()
    try:
        yield inbox
    finally:
        inbox.close()


def _deliver(redis_client, input: str, **extra: Any) -> str:
    """Dispatch, retrying while the node is between connections."""
    deadline = time.monotonic() + 5.0
    while True:
        try:
            return work_wire.dispatch_work(redis_client, input, _contract(**extra))
        except work_wire.WorkUndelivered:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def _received(inbox: FieldInbox, count: int) -> list[dict[str, str]]:
    got: list[dict[str, str]] = []
    _wait(
        lambda: bool(got.extend(inbox.drain(timeout=0.1))) or len(got) >= count,
        message=f"{count} order(s) at the factory",
    )
    return got


@pytest.mark.redis
def test_the_work_stage_listener_reconnects_after_the_link_drops(
    stage, redis_client
) -> None:
    redis_client.client_kill_filter(_type="pubsub")
    _wait(lambda: stage.errors.messages, message="the listener to notice")
    assert "listener down" in stage.errors.messages[0]

    _wait(stage._listening.is_set, message="the listener to resubscribe")
    # Subscribed only now: the kill above drops every pubsub connection.
    factory_inbox = FieldInbox(redis_client, work_wire.work_channel(FACTORY))
    factory_inbox.listen()
    order_id = _deliver(redis_client, STAGE, order_id=work_wire.new_order_id())
    (got,) = _received(factory_inbox, 1)
    factory_inbox.close()
    forwarded = redis_client.hgetall(work_wire.work_key(got["key"].split(":", 1)[1]))
    assert forwarded["input_id"] == FACTORY
    assert forwarded["when"] == "now"
    assert order_id  # the order that woke the stage
    assert stage._fault == ""


@pytest.mark.redis
def test_one_bad_order_does_not_end_the_work_stage_listener(
    stage, redis_client, factory_inbox, monkeypatch
) -> None:
    import task_stage_app as app

    real = app.assemble_package
    calls: list[int] = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("bad order")
        return real(*args, **kwargs)

    monkeypatch.setattr(app, "assemble_package", flaky)
    _deliver(redis_client, STAGE)
    _wait(lambda: stage.errors.messages, message="the failure to be reported")
    assert "bad order" in stage.errors.messages[-1]

    _deliver(redis_client, STAGE)
    assert len(_received(factory_inbox, 1)) == 1
    assert stage._thread.is_alive()


@pytest.mark.redis
def test_a_work_stage_with_no_task_input_says_so(stage, redis_client) -> None:
    stage.inputs.clear()
    order_id = _deliver(redis_client, STAGE, order_id=work_wire.new_order_id())
    _wait(lambda: stage._fault, message="the fault")
    assert "no TASK input" in stage._fault
    assert order_id in stage._fault
    assert any("no TASK input" in message for message in stage.errors.messages)
    assert redis_client.exists(work_wire.work_key(order_id))  # kept for inspection


@pytest.mark.redis
def test_a_work_stage_flags_a_factory_nobody_is_listening_on(
    stage, redis_client
) -> None:
    # No factory_inbox: the forward reaches no subscriber.
    _deliver(redis_client, STAGE)
    _wait(lambda: "not listening" in stage._fault, message="the fault")
    assert FACTORY in stage._fault


@pytest.mark.redis
@pytest.mark.usefixtures("offline_preview")
def test_a_work_stage_closes_its_redis_client_on_shutdown(redis_client, monkeypatch) -> None:
    import task_stage_app as app

    node = app.TaskStage()
    node._member_id = STAGE
    node._start()
    assert node.ensure_listen(5.0)
    client = node._redis
    closed: list[int] = []
    real_close = client.close
    client.close = lambda: closed.append(1) or real_close()
    node.shutdown()
    assert closed
    assert node._redis is None and node._inbox is None


@pytest.fixture
def switch(offline_preview, redis_client, monkeypatch):
    import switch_app as app

    monkeypatch.setattr(app, "LISTEN_RETRY_SEC", 0.05)
    monkeypatch.setattr(app, "LISTEN_RETRY_MAX_SEC", 0.1)
    errors = _Errors()
    monkeypatch.setattr(app, "log_fe_error", errors)
    monkeypatch.setattr(app, "clear_fe_error", lambda *_a, **_k: None)
    inputs = [{"input_id": FACTORY, "graphtype": "cloud"}]
    monkeypatch.setattr(app, "connected_addressed_inputs", lambda _tag, _route: list(inputs))
    node = app.Switch()
    node._member_id = SWITCH
    node._start()
    assert node.ensure_listen(5.0)
    node.errors = errors
    node.inputs = inputs
    try:
        yield node
    finally:
        node.shutdown()


@pytest.mark.redis
def test_the_switch_listener_reconnects_and_survives_a_bad_order(
    switch, redis_client, monkeypatch
) -> None:
    import switch_app as app

    redis_client.client_kill_filter(_type="pubsub")
    _wait(lambda: switch.errors.messages, message="the listener to notice")
    assert "listener down" in switch.errors.messages[0]
    _wait(switch._listening.is_set, message="the listener to resubscribe")
    factory_inbox = FieldInbox(redis_client, work_wire.work_channel(FACTORY))
    factory_inbox.listen()

    real = app.payloads_for
    calls: list[int] = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("bad payload")
        return real(*args, **kwargs)

    monkeypatch.setattr(app, "payloads_for", flaky)
    _deliver(redis_client, SWITCH)
    _wait(lambda: any("bad payload" in m for m in switch.errors.messages), message="the report")
    _deliver(redis_client, SWITCH)
    assert len(_received(factory_inbox, 1)) == 1
    factory_inbox.close()
    assert switch._thread.is_alive()


@pytest.mark.redis
def test_a_switch_with_no_input_on_its_output_says_so(switch, redis_client) -> None:
    switch.inputs.clear()
    order_id = _deliver(redis_client, SWITCH, order_id=work_wire.new_order_id())
    _wait(lambda: switch._fault, message="the fault")
    assert "no input on the" in switch._fault
    assert order_id in switch._fault
    assert redis_client.exists(work_wire.work_key(order_id))


@pytest.mark.redis
@pytest.mark.usefixtures("offline_preview")
def test_a_switch_closes_its_redis_client_on_shutdown(redis_client) -> None:
    import switch_app as app

    node = app.Switch()
    node._member_id = SWITCH
    node._start()
    assert node.ensure_listen(5.0)
    client = node._redis
    closed: list[int] = []
    real_close = client.close
    client.close = lambda: closed.append(1) or real_close()
    node.shutdown()
    assert closed
    assert node._redis is None and node._inbox is None


# --- 1d. IssueSelector claim window ------------------------------------------


@pytest.mark.usefixtures("offline_preview")
def test_a_session_claim_expires_after_its_window() -> None:
    import issue_selector_app as app

    node = app.IssueSelector()
    now = time.monotonic()
    node._session_orders = {
        "stale": now - app.SESSION_CLAIM_TTL_SEC - 1,
        "fresh": now,
    }
    assert node._live_session_orders() == {"fresh"}
    assert "stale" not in node._session_orders  # pruned, not just hidden
    assert 10 * 60 <= app.SESSION_CLAIM_TTL_SEC <= 15 * 60


@pytest.mark.redis
@pytest.mark.usefixtures("offline_preview")
def test_a_ticket_comes_back_when_its_claim_expires_with_no_run(
    redis_client, fake_gh
) -> None:
    import samdesk_contracts.human_gate as human_gate
    import issue_selector_app as app
    from samdesk_contracts.human_gate import LABEL_AGENT_READY

    fake_gh.add_issue(42, "lost", "Nothing ever started.")
    order_id = work_wire.new_order_id()
    redis_client.hset(
        work_wire.work_key(order_id),
        mapping=work_wire.stringify_work(
            _contract(order_id=order_id, issue="42", input_id=TEST_INPUT_ID)
        ),
    )
    node = app.IssueSelector()
    node._redis = redis_client
    node._session_orders[order_id] = time.monotonic()
    with fake_gh.install(human_gate):
        ok, tickets, err = node._fetch_labeled("acme", "widgets", LABEL_AGENT_READY)
    assert ok and not err
    assert tickets == []  # claimed: this process just sent it

    node._session_orders[order_id] = time.monotonic() - app.SESSION_CLAIM_TTL_SEC - 1
    with fake_gh.install(human_gate):
        ok, tickets, err = node._fetch_labeled("acme", "widgets", LABEL_AGENT_READY)
    assert ok and not err
    assert [ticket.id for ticket in tickets] == [42]


@pytest.mark.canvas
@pytest.mark.usefixtures("offline_preview")
def test_issue_selector_reports_an_undelivered_order(dpg_context, monkeypatch) -> None:
    import issue_selector_app as app
    from issue_selector_app import IssueTicket, IssueSelector

    monkeypatch.setattr(IssueSelector, "_connect_redis", lambda self: None)
    node = IssueSelector()
    node._redis = object()
    node._root_tag = "gate"
    app._LIVE["gate"] = node
    try:
        node._rows[9] = IssueTicket(9, "unheard", "body", REPO_URL)

        def undelivered(*_a, **_k):
            raise work_wire.WorkUndelivered("nobody listens", order_id="o-9", input_id="x")

        monkeypatch.setattr(app, "dispatch_to_connected_inputs", undelivered)
        assert app.send_tickets("gate", 9) is False
        assert 9 in node._rows  # nothing was delivered, so the ticket stays
        assert "o-9" not in node._session_orders

        node._rows[10] = IssueTicket(10, "half", "body", REPO_URL)

        def half(*_a, **_k):
            raise work_wire.WorkUndelivered("one missed", delivered=["o-10"])

        monkeypatch.setattr(app, "dispatch_to_connected_inputs", half)
        app.send_tickets("gate", 10)
        assert "o-10" in node._session_orders  # the one that landed is claimed
        assert 10 not in node._rows
    finally:
        app._LIVE.pop("gate", None)


# --- 2. CursorRemoteFactory recovers CLOUDQUEUE only --------------------------------


def _remote_manager(redis_client, runtime):
    from CloudRemoteManager.manager import CloudRemoteManager

    return CloudRemoteManager(
        redis=redis_client,
        runtime=runtime,
        input_id=INPUT,
        machines=lambda: ["devbox"],
        machine_poll_interval=10_000,
        run_poll_interval=0.0,
        retry_delay=0.0,
    )


def _store_for(redis_client, input: str) -> str:
    order_id = work_wire.new_order_id()
    redis_client.hset(
        work_wire.work_key(order_id),
        mapping=work_wire.stringify_work(
            _contract(order_id=order_id, input_id=input, title="forgotten ticket")
        ),
    )
    return order_id


@pytest.mark.redis
def test_a_forgotten_work_hash_does_not_launch_when_a_machine_is_picked(
    redis_client, fake_cloud_factory
) -> None:
    stale = _store_for(redis_client, INPUT)  # no CLOUDQUEUE entry, no run
    redis_client.hset(remote_wire.cloudtarget_key(INPUT), mapping={"machine": "devbox"})

    manager = _remote_manager(redis_client, fake_cloud_factory)
    assert manager.poll_orders() == 0
    assert manager.pending_count == 0
    assert fake_cloud_factory.launches == []
    assert redis_client.exists(work_wire.work_key(stale))  # left alone, not deleted


@pytest.mark.redis
def test_a_queued_order_is_still_recovered_after_a_restart(
    redis_client, fake_cloud_factory
) -> None:
    stale = _store_for(redis_client, INPUT)
    queued = _store_for(redis_client, INPUT)
    other = _store_for(redis_client, "someone-else")
    redis_client.rpush(remote_wire.cloudqueue_key(INPUT), queued, other)
    redis_client.hset(remote_wire.cloudtarget_key(INPUT), mapping={"machine": "devbox"})

    manager = _remote_manager(redis_client, fake_cloud_factory)
    assert manager.poll_orders() == 1
    (launch,) = fake_cloud_factory.launches
    assert launch["title"] == "forgotten ticket"
    assert manager.pending_count == 0
    ran = {
        redis_client.hget(key, "order_id")
        for key in redis_client.scan_iter(match=f"{remote_wire.REMOTERUN_PREFIX}*")
    }
    assert ran == {queued}  # not the stale one, not another input's
    assert stale not in ran and other not in ran


# --- 3, 5. The cloud manager: cancel retry and fixes_pr -------------------------------


AGENT = "bc-lock0001"
PR_URL = "https://github.com/acme/widgets/pull/31"


class _Runtime:
    """Scripted polls and a cancel that fails a set number of times."""

    def __init__(
        self,
        polls: list[RunStatus],
        *,
        cancel_failures: int = 0,
        found: list[list[str]] | None = None,
    ) -> None:
        self._polls = list(polls)
        self.cancel_failures = cancel_failures
        # The run ids each successful ``cancel`` reports it had to cancel.
        self.found = [list(ids) for ids in (found or [])]
        self.on_cancel: Any = None
        self.cancel_calls: list[str] = []
        self.poll_calls = 0

    def launch(self, order: dict[str, Any]) -> RunHandle:
        _ = order
        return RunHandle(run_key=AGENT, run_id="run-lock")

    def poll(self, run_key: str) -> RunStatus:
        _ = run_key
        self.poll_calls += 1
        if self._polls:
            return self._polls.pop(0)
        return RunStatus(status=cloud_wire.STATUS_RUNNING)

    def cancel(self, run_key: str) -> list[str]:
        self.cancel_calls.append(run_key)
        if self.on_cancel is not None:
            self.on_cancel()
        if self.cancel_failures > 0:
            self.cancel_failures -= 1
            raise AgentRunError("cancel timed out")
        return self.found.pop(0) if self.found else []


class _Counted:
    """The manager's publish and PR-link calls, counted."""

    def __init__(self, manager, monkeypatch) -> None:
        self.links: list[str] = []
        self.publishes: list[str] = []
        real_publish = manager._publish

        def publish(**kwargs: Any):
            self.publishes.append(kwargs["status"])
            return real_publish(**kwargs)

        monkeypatch.setattr(manager, "_publish", publish)
        monkeypatch.setattr(
            manager, "_link_pull_request", lambda _run, url: self.links.append(url)
        )


def _cloud_manager(redis_client, runtime):
    from CloudFactoryManager.manager import CloudFactoryManager

    manager = CloudFactoryManager(
        redis=redis_client,
        runtime=runtime,
        input_id=TEST_INPUT_ID,
        run_poll_interval=0.0,
        retry_delay=0.0,
    )
    manager.ensure_listen()
    return manager


def _runs(redis_client) -> dict[str, dict[str, str]]:
    return {
        cloud_wire.agent_id_from_key(key): redis_client.hgetall(key)
        for key in redis_client.scan_iter(match=f"{cloud_wire.CLOUDRUN_PREFIX}*")
    }


def _finished(read_stream) -> list[dict[str, str]]:
    return [f for _id, f in read_stream(cloud_wire.CLOUDFINISHED_STREAM)]


@pytest.mark.redis
def test_a_failed_cancel_after_a_handoff_is_retried_without_a_second_handoff(
    redis_client, read_stream, monkeypatch
) -> None:
    runtime = _Runtime(
        [RunStatus(status=cloud_wire.STATUS_RUNNING, result=PR_URL)], cancel_failures=1
    )
    manager = _cloud_manager(redis_client, runtime)
    counted = _Counted(manager, monkeypatch)
    order_id = work_wire.dispatch_work(redis_client, TEST_INPUT_ID, _contract())
    assert manager.poll_orders() == 1

    assert manager.poll_runs() == 0  # the agent could not be stopped: not finished
    kept = _runs(redis_client)[AGENT]
    assert kept["cancel_pending"] == "1"
    assert kept["settle"] == "handoff" and kept["settle_url"] == PR_URL
    assert kept["pr_url"] == ""
    assert [agent for agent, _run in manager.live_runs()] == [AGENT]
    # Nothing was reported or linked while the agent may still be working.
    assert redis_client.hgetall(cloud_wire.cloudsettled_key(order_id)) == {}
    assert counted.links == [] and counted.publishes == []

    assert manager.poll_runs() == 0  # the retry only stops the agent
    assert runtime.cancel_calls == [AGENT, AGENT]
    assert AGENT not in _runs(redis_client)
    settled = redis_client.hgetall(cloud_wire.cloudsettled_key(order_id))
    assert settled["status"] == cloud_wire.STATUS_FINISHED and settled["pr_url"] == PR_URL
    assert runtime.poll_calls == 1  # the retry only cancels; it does not poll
    assert counted.links == [PR_URL]  # linked once
    assert counted.publishes == [cloud_wire.STATUS_FINISHED]  # published once
    assert _finished(read_stream) == []


def _terminal_runtime(monkeypatch, *, status: str = "finished", cancel_error: BaseException | None = None):
    """The real cloud runtime, pointed at one scripted run."""
    from CloudFactoryManager.runtime import CursorCloudFactory

    cancelled: list[tuple[str, str | None]] = []
    run = SimpleNamespace(
        id="run-done",
        created_at="01",
        status=status,
        git=SimpleNamespace(branches=(SimpleNamespace(pr_url=PR_URL),)),
    )

    class _Client:
        async def list_runs(self, agent_id, *, runtime=None, api_key=None, **_kwargs):
            _ = agent_id, runtime, api_key
            return [run]

        async def cancel_run(self, run_id, *, agent_id=None):
            cancelled.append((run_id, agent_id))
            # Cursor shows the run over once the cancel (or the refusal) landed.
            run.status = "finished" if cancel_error is not None else "cancelled"
            if cancel_error is not None:
                raise cancel_error

    runtime = CursorCloudFactory(api_key="key")

    async def fake_client():
        return _Client()

    monkeypatch.setattr(runtime, "_ensure_client", fake_client)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
    monkeypatch.setattr(runtime, "follow", lambda *_args, **_kwargs: None)
    runtime.cancelled = cancelled  # type: ignore[attr-defined]
    return runtime


@pytest.mark.redis
def test_a_finished_run_is_handed_off_without_calling_cancel(
    redis_client, monkeypatch
) -> None:
    """Cursor already finished the run. CancelRun is refused, so the hash drops."""
    runtime = _terminal_runtime(monkeypatch)
    manager = _cloud_manager(redis_client, runtime)
    order_id = work_wire.dispatch_work(redis_client, TEST_INPUT_ID, _contract())
    redis_client.hset(
        cloud_wire.cloudrun_key(AGENT),
        mapping=cloud_wire.cloudrun_fields(
            order_id=order_id,
            repo_url=REPO_URL,
            title="Document the frame pump",
            status=cloud_wire.STATUS_RUNNING,
            run_id="run-done",
        ),
    )

    assert manager.poll_runs() == 1
    assert AGENT not in _runs(redis_client)
    assert runtime.cancelled == []
    settled = redis_client.hgetall(cloud_wire.cloudsettled_key(order_id))
    assert settled["status"] == cloud_wire.STATUS_FINISHED
    assert settled["pr_url"] == PR_URL


@pytest.mark.redis
def test_a_finished_run_stuck_on_cancel_retry_is_dropped(
    redis_client, monkeypatch
) -> None:
    """The live bug: settlement is finished, and cancel keeps being refused."""
    runtime = _terminal_runtime(monkeypatch)
    manager = _cloud_manager(redis_client, runtime)
    order_id = work_wire.dispatch_work(redis_client, TEST_INPUT_ID, _contract())
    redis_client.hset(
        cloud_wire.cloudrun_key(AGENT),
        mapping={
            **cloud_wire.cloudrun_fields(
                order_id=order_id,
                repo_url=REPO_URL,
                title="Document the frame pump",
                status=cloud_wire.STATUS_RUNNING,
                run_id="run-done",
            ),
            "cancel_pending": "1",
            "settle": "drop",
        },
    )
    cloud_wire.publish_finished(
        redis_client,
        cloud_wire.cloudfinished_fields(
            order_id=order_id,
            status=cloud_wire.STATUS_FINISHED,
            agent_id=AGENT,
            pr_url=PR_URL,
        ),
        stream=False,
    )

    assert manager.poll_runs() == 0
    assert AGENT not in _runs(redis_client)
    assert runtime.cancelled == []
    settled = redis_client.hgetall(cloud_wire.cloudsettled_key(order_id))
    assert settled["status"] == cloud_wire.STATUS_FINISHED
    assert settled["pr_url"] == PR_URL


@pytest.mark.redis
def test_run_not_cancellable_while_the_status_still_says_running_drops_the_hash(
    redis_client, monkeypatch
) -> None:
    runtime = _terminal_runtime(
        monkeypatch,
        status="running",
        cancel_error=RuntimeError(
            "invalid_argument: [run_not_cancellable] Run is already finished"
        ),
    )
    manager = _cloud_manager(redis_client, runtime)
    order_id = work_wire.dispatch_work(redis_client, TEST_INPUT_ID, _contract())
    redis_client.hset(
        cloud_wire.cloudrun_key(AGENT),
        mapping={
            **cloud_wire.cloudrun_fields(
                order_id=order_id,
                repo_url=REPO_URL,
                title="Document the frame pump",
                status=cloud_wire.STATUS_RUNNING,
                run_id="run-done",
            ),
            "cancel_pending": "1",
            "settle": "drop",
        },
    )

    assert manager.poll_runs() == 0
    assert AGENT not in _runs(redis_client)
    assert runtime.cancelled == [("run-done", AGENT)]


@pytest.mark.redis
def test_a_failed_cancel_of_a_failed_run_keeps_retrying_until_it_lands(
    redis_client, read_stream, monkeypatch
) -> None:
    runtime = _Runtime(
        [RunStatus(status=cloud_wire.STATUS_ERROR, detail="boom")], cancel_failures=2
    )
    manager = _cloud_manager(redis_client, runtime)
    counted = _Counted(manager, monkeypatch)
    work_wire.dispatch_work(redis_client, TEST_INPUT_ID, _contract())
    assert manager.poll_orders() == 1

    assert manager.poll_runs() == 1
    assert _runs(redis_client)[AGENT]["cancel_pending"] == "1"
    assert len(_finished(read_stream)) == 1

    manager.poll_runs()  # still failing: the VM may be running, so the hash stays
    assert _runs(redis_client)[AGENT]["cancel_pending"] == "1"

    manager.poll_runs()  # lands
    assert AGENT not in _runs(redis_client)
    assert runtime.cancel_calls == [AGENT] * 3
    assert counted.publishes == [cloud_wire.STATUS_ERROR]
    assert len(_finished(read_stream)) == 1  # one failure report, not three


@pytest.mark.redis
def test_a_fix_on_a_dev_head_is_a_fix_when_the_order_names_the_pull(
    redis_client, read_stream, monkeypatch
) -> None:
    """``ref=dev`` alone means a new pull. ``fixes_pr`` says it is not."""
    runtime = _Runtime(
        [
            RunStatus(status=cloud_wire.STATUS_RUNNING, result=PR_URL),
            RunStatus(
                status=cloud_wire.STATUS_RUNNING, result=PR_URL, provider_finished=True
            ),
        ]
    )
    manager = _cloud_manager(redis_client, runtime)
    counted = _Counted(manager, monkeypatch)
    work_wire.dispatch_work(
        redis_client,
        TEST_INPUT_ID,
        _contract(ref="dev", issue="31", **{work_wire.FIXES_PR_FIELD: "31"}),
    )
    assert manager.poll_orders() == 1
    assert _runs(redis_client)[AGENT][work_wire.FIXES_PR_FIELD] == "31"

    assert manager.poll_runs() == 0  # the URL is the existing pull, not a handoff
    assert runtime.cancel_calls == []

    assert manager.poll_runs() == 1
    assert runtime.cancel_calls == [AGENT]
    assert _runs(redis_client)[AGENT]["pr_url"] == PR_URL
    assert counted.links == []  # no "Closes #31": 31 is the pull itself
    assert _finished(read_stream) == []


@pytest.mark.redis
def test_a_dev_head_without_fixes_pr_still_hands_off_on_the_first_url(
    redis_client, monkeypatch
) -> None:
    """Without the field the ref decides, as before."""
    runtime = _Runtime([RunStatus(status=cloud_wire.STATUS_RUNNING, result=PR_URL)])
    manager = _cloud_manager(redis_client, runtime)
    counted = _Counted(manager, monkeypatch)
    work_wire.dispatch_work(redis_client, TEST_INPUT_ID, _contract(ref="dev", issue="31"))
    assert manager.poll_orders() == 1
    assert work_wire.FIXES_PR_FIELD not in _runs(redis_client)[AGENT]
    assert manager.poll_runs() == 1
    assert counted.links == [PR_URL]
    assert runtime.cancel_calls == [AGENT]


@pytest.mark.redis
def test_a_failed_cancel_of_a_finished_fix_is_retried_then_recorded(
    redis_client
) -> None:
    runtime = _Runtime(
        [
            RunStatus(
                status=cloud_wire.STATUS_RUNNING, result=PR_URL, provider_finished=True
            )
        ],
        cancel_failures=1,
    )
    manager = _cloud_manager(redis_client, runtime)
    work_wire.dispatch_work(
        redis_client,
        TEST_INPUT_ID,
        _contract(ref="main", issue="31", **{work_wire.FIXES_PR_FIELD: "31"}),
    )
    assert manager.poll_orders() == 1

    assert manager.poll_runs() == 0  # not finished while the agent may still run
    kept = _runs(redis_client)[AGENT]
    assert kept["pr_url"] == ""  # not recorded while the VM may still run
    assert kept["cancel_pending"] == "1"
    assert [agent for agent, _run in manager.live_runs()] == [AGENT]

    manager.poll_runs()
    done = _runs(redis_client)[AGENT]
    assert done["pr_url"] == PR_URL
    assert "cancel_pending" not in done
    assert manager.live_runs() == []
    assert runtime.cancel_calls == [AGENT, AGENT]


# --- #533: finished means the cloud agent is stopped --------------------------------

WATCH_KEY = f"{cloud_wire.CLOUDRUN_PREFIX.rstrip(':')}WATCH:{AGENT}"


def _handoff_manager(redis_client, runtime):
    manager = _cloud_manager(redis_client, runtime)
    order_id = work_wire.dispatch_work(redis_client, TEST_INPUT_ID, _contract())
    assert manager.poll_orders() == 1
    return manager, order_id


@pytest.mark.redis
def test_a_pr_url_on_a_running_run_is_not_finished_until_the_agent_is_stopped(
    redis_client, read_stream, monkeypatch
) -> None:
    runtime = _Runtime([RunStatus(status=cloud_wire.STATUS_RUNNING, result=PR_URL)])
    manager, order_id = _handoff_manager(redis_client, runtime)
    counted = _Counted(manager, monkeypatch)
    seen: dict[str, Any] = {}

    def at_cancel() -> None:
        seen["settled"] = redis_client.hgetall(cloud_wire.cloudsettled_key(order_id))
        seen["run"] = _runs(redis_client)[AGENT]
        seen["links"] = list(counted.links)

    runtime.on_cancel = at_cancel

    assert manager.poll_runs() == 1

    # While the stop was in flight nothing said finished, and the run was still
    # on the registry, marked as stopping.
    assert seen["settled"] == {} and seen["links"] == []
    assert seen["run"]["cancel_pending"] == "1" and seen["run"]["pr_url"] == ""
    # After it landed: finished, once, with the URL.
    settled = redis_client.hgetall(cloud_wire.cloudsettled_key(order_id))
    assert settled["status"] == cloud_wire.STATUS_FINISHED and settled["pr_url"] == PR_URL
    assert AGENT not in _runs(redis_client)
    assert counted.links == [PR_URL]
    assert _finished(read_stream) == []


@pytest.mark.redis
def test_a_failed_stop_keeps_the_order_running_until_a_retry_lands(
    redis_client, read_stream, monkeypatch
) -> None:
    runtime = _Runtime(
        [RunStatus(status=cloud_wire.STATUS_RUNNING, result=PR_URL)], cancel_failures=2
    )
    manager, order_id = _handoff_manager(redis_client, runtime)
    counted = _Counted(manager, monkeypatch)

    for _attempt in range(2):
        assert manager.poll_runs() == 0
        assert redis_client.hgetall(cloud_wire.cloudsettled_key(order_id)) == {}
        assert [agent for agent, _run in manager.live_runs()] == [AGENT]
    assert counted.publishes == [] and counted.links == []

    manager.poll_runs()
    settled = redis_client.hgetall(cloud_wire.cloudsettled_key(order_id))
    assert settled["status"] == cloud_wire.STATUS_FINISHED and settled["pr_url"] == PR_URL
    assert AGENT not in _runs(redis_client)
    assert runtime.cancel_calls == [AGENT] * 3
    assert counted.publishes == [cloud_wire.STATUS_FINISHED]
    assert _finished(read_stream) == []


@pytest.mark.redis
def test_a_run_started_after_the_handoff_is_cancelled_and_logged(
    redis_client, monkeypatch, caplog
) -> None:
    runtime = _Runtime(
        [RunStatus(status=cloud_wire.STATUS_RUNNING, result=PR_URL)],
        found=[[], ["run-2"], []],
    )
    manager, order_id = _handoff_manager(redis_client, runtime)
    assert manager.poll_runs() == 1
    assert redis_client.hget(WATCH_KEY, "relapses") == "0"
    assert runtime.cancel_calls == [AGENT]  # the stop is the first check

    manager._watch_next.clear()  # the next check is due
    with caplog.at_level(logging.WARNING, logger="CursorCloudFactory.manager"):
        manager.poll_runs()  # the watch finds run-2, a run the agent started later
    assert runtime.cancel_calls == [AGENT, AGENT]
    assert "run-2" in caplog.text and AGENT in caplog.text
    assert redis_client.hget(WATCH_KEY, "relapses") == "1"
    # The order stays finished, and nothing new was reported for it.
    assert (
        redis_client.hget(cloud_wire.cloudsettled_key(order_id), "status")
        == cloud_wire.STATUS_FINISHED
    )

    manager._watch_next.clear()
    manager.poll_runs()  # a clean check: still inside the (restarted) window
    assert runtime.cancel_calls == [AGENT] * 3
    assert redis_client.exists(WATCH_KEY)


@pytest.mark.redis
def test_the_watch_ends_after_its_window_and_stops_asking(
    redis_client, monkeypatch
) -> None:
    import CloudFactoryManager.manager as manager_module

    monkeypatch.setattr(manager_module, "WATCH_AFTER_HANDOFF_SEC", 0.0)
    runtime = _Runtime([RunStatus(status=cloud_wire.STATUS_RUNNING, result=PR_URL)])
    manager, _order_id = _handoff_manager(redis_client, runtime)
    assert manager.poll_runs() == 1
    assert redis_client.exists(WATCH_KEY)

    manager.poll_runs()  # not due yet: the stop was the first check
    assert runtime.cancel_calls == [AGENT]
    manager._watch_next.clear()
    manager.poll_runs()  # the last check: nothing live, window over
    assert not redis_client.exists(WATCH_KEY)
    assert runtime.cancel_calls == [AGENT, AGENT]

    manager._watch_next.clear()
    manager.poll_runs()
    assert runtime.cancel_calls == [AGENT, AGENT]  # no further questions


def _two_run_runtime(monkeypatch):
    """The real runtime against a client whose runs the test controls.

    ``runs`` maps run id to status. Cancelling a run ends it. Each ``list_runs``
    first applies the next scripted change (a run that appears between two
    calls), then answers.
    """
    from CloudFactoryManager.runtime import CursorCloudFactory

    runs: dict[str, str] = {}
    script: list[dict[str, str]] = []
    cancelled: list[tuple[str, str | None]] = []
    listed: list[int] = []

    def snapshot():
        return [
            SimpleNamespace(
                id=run_id,
                created_at=f"{index:02d}",
                status=status,
                git=SimpleNamespace(
                    branches=(SimpleNamespace(pr_url=PR_URL),) if run_id == "run-1" else ()
                ),
            )
            for index, (run_id, status) in enumerate(runs.items(), start=1)
        ]

    class _Client:
        async def list_runs(self, agent_id, *, runtime=None, api_key=None, **_kwargs):
            _ = agent_id, runtime, api_key
            if script:
                runs.update(script.pop(0))
            listed.append(len(runs))
            return snapshot()

        async def cancel_run(self, run_id, *, agent_id=None):
            cancelled.append((run_id, agent_id))
            runs[run_id] = "cancelled"

    runtime = CursorCloudFactory(api_key="key")

    async def fake_client():
        return _Client()

    monkeypatch.setattr(runtime, "_ensure_client", fake_client)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
    monkeypatch.setattr(runtime, "follow", lambda *_args, **_kwargs: None)
    runtime.cancel_verify_sec = 0.0
    return runtime, runs, script, cancelled


@pytest.mark.redis
def test_a_new_run_beside_a_finished_one_is_cancelled_before_the_order_is_finished(
    redis_client, monkeypatch, caplog
) -> None:
    """The newest run was over with the PR; Cursor then gave the agent another."""
    runtime, runs, script, cancelled = _two_run_runtime(monkeypatch)
    runs["run-1"] = "finished"  # what the poll sees: a finished run with the PR
    manager = _cloud_manager(redis_client, runtime)
    order_id = work_wire.dispatch_work(redis_client, TEST_INPUT_ID, _contract())
    redis_client.hset(
        cloud_wire.cloudrun_key(AGENT),
        mapping=cloud_wire.cloudrun_fields(
            order_id=order_id,
            repo_url=REPO_URL,
            title="Document the frame pump",
            status=cloud_wire.STATUS_RUNNING,
            run_id="run-1",
        ),
    )
    settled_at_cancel: list[dict[str, str]] = []
    real_cancel = runtime._send_cancel

    async def spying_cancel(client, agent_id, run):
        settled_at_cancel.append(redis_client.hgetall(cloud_wire.cloudsettled_key(order_id)))
        return await real_cancel(client, agent_id, run)

    monkeypatch.setattr(runtime, "_send_cancel", spying_cancel)
    # Call 1 is the poll, call 2 is the stop: run-2 appears between them.
    script.extend([{}, {"run-2": "running"}])
    with caplog.at_level(logging.INFO, logger="CursorCloudFactory.runtime"):
        assert manager.poll_runs() == 1

    assert cancelled == [("run-2", AGENT)]
    assert settled_at_cancel == [{}], "nothing was reported before run-2 was cancelled"
    settled = redis_client.hgetall(cloud_wire.cloudsettled_key(order_id))
    assert settled["status"] == cloud_wire.STATUS_FINISHED
    # The handoff log names the agent, every run and its status.
    assert f"Cloud agent {AGENT} runs at stop: run-1=finished, run-2=running" in caplog.text

    # A third run later is found by the watch and cancelled as well.
    script.append({"run-3": "running"})
    manager._watch_next.clear()
    with caplog.at_level(logging.WARNING, logger="CursorCloudFactory.manager"):
        manager.poll_runs()
    assert cancelled == [("run-2", AGENT), ("run-3", AGENT)]
    assert "run-3" in caplog.text
    assert redis_client.hget(WATCH_KEY, "relapses") == "1"

def test_fixes_pr_rides_through_the_stage_and_the_switch() -> None:
    from switch_app import payloads_for
    from task_stage_app import assemble_package

    fields = _contract(order_id="o-1", input_id=STAGE, **{work_wire.FIXES_PR_FIELD: "31"})
    package = assemble_package(fields, who="grok", where="cloud", graphtype="cloud")
    assert package[work_wire.FIXES_PR_FIELD] == "31"
    ((_input, routed),) = payloads_for(package, [{"input_id": "f", "graphtype": "cloud"}])
    assert routed[work_wire.FIXES_PR_FIELD] == "31"
    order = work_wire.cloud_order_from_work({**routed, "order_id": "o-1"})
    assert order[work_wire.FIXES_PR_FIELD] == "31"
    plain = work_wire.cloud_order_from_work(_contract(order_id="o-2"))
    assert plain[work_wire.FIXES_PR_FIELD] == ""


@pytest.mark.canvas
@pytest.mark.usefixtures("offline_preview")
def test_merge_resolver_sets_fixes_pr(dpg_context, monkeypatch) -> None:
    import merge_resolver_app as mr
    from merge_resolver_app import GateRow, MergeResolver

    monkeypatch.setattr(MergeResolver, "_connect_redis", lambda self: None)
    sent: list[dict[str, Any]] = []

    def capture(_client, _root, contract, **_kw):
        sent.append(dict(contract))
        return [f"order-{len(sent)}"]

    monkeypatch.setattr(mr, "dispatch_to_connected_inputs", capture)

    resolver = MergeResolver()
    resolver._redis = object()
    resolver._current_repo_url = REPO_URL
    resolver._root_tag = "merge"
    resolver._rows[12] = GateRow(12, "conflict", f"{REPO_URL}/pull/12", "dev", "main")
    mr._LIVE["merge"] = resolver
    try:
        assert mr.send_ticket("merge", 12) is True
    finally:
        mr._LIVE.pop("merge", None)
    assert sent[0][work_wire.FIXES_PR_FIELD] == "12" and sent[0]["ref"] == "dev"



def _drain(node) -> list[tuple]:
    import queue

    out = []
    while True:
        try:
            out.append(node._ui_queue.get_nowait())
        except queue.Empty:
            return out


# --- 6, 7. The SDK runtime -------------------------------------------------------------


def test_an_sdk_call_that_never_answers_times_out() -> None:
    from CloudFactoryManager.runtime import CursorCloudFactory, SdkCallTimeout

    runtime = CursorCloudFactory(api_key="key")
    runtime._call_timeout = 0.2
    cancelled: list[int] = []

    async def hang() -> None:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(1)
            raise

    try:
        started = time.monotonic()
        with pytest.raises(AgentRunError) as caught:
            runtime._run(hang())
        assert isinstance(caught.value, SdkCallTimeout)
        assert "timed out" in str(caught.value)
        assert time.monotonic() - started < 5
        _wait(lambda: cancelled, message="the hung coroutine to be cancelled")
        assert runtime._run(asyncio.sleep(0, "ok")) == "ok"  # the loop is still usable
    finally:
        runtime.close()


def test_a_launch_that_hangs_is_a_startup_error(monkeypatch) -> None:
    from CloudFactoryManager.runtime import CursorCloudFactory

    runtime = CursorCloudFactory(api_key="key")
    runtime._call_timeout = 0.2

    async def hang(_url: str) -> None:
        await asyncio.sleep(30)

    monkeypatch.setattr(runtime, "_confirm_repo_connected", hang)
    try:
        with pytest.raises(AgentStartupError) as caught:
            runtime.launch(
                {
                    "repo_url": REPO_URL,
                    "instructions": "do it",
                    "title": "t",
                    "model": "auto",
                }
            )
        assert "timed out" in str(caught.value)
    finally:
        runtime.close()


def test_a_step_of_the_launch_that_hangs_is_bounded(monkeypatch) -> None:
    import CloudFactoryManager.runtime as module

    monkeypatch.setattr(module, "SDK_CALL_TIMEOUT_SEC", 0.2)
    runtime = module.CursorCloudFactory(api_key="key")

    class _Agents:
        async def create(self, **_kw: Any) -> None:
            await asyncio.sleep(30)

    async def client() -> Any:
        return SimpleNamespace(agents=_Agents())

    monkeypatch.setattr(runtime, "_ensure_client", client)
    try:
        with pytest.raises(AgentStartupError) as caught:
            asyncio.run(
                runtime._async_launch(
                    model="auto",
                    cloud=object(),
                    instructions="do it",
                    title="t",
                    repo_url="",
                    pictures=(),
                    repo_checked=True,
                    trace_fields={},
                )
            )
        assert "timed out" in str(caught.value)
    finally:
        runtime.close()


def test_two_callers_share_one_bridge(monkeypatch) -> None:
    from CloudFactoryManager.runtime import CursorCloudFactory

    runtime = CursorCloudFactory(api_key="key")
    launched: list[object] = []

    async def slow_bridge() -> object:
        client = object()
        await asyncio.sleep(0.1)  # the window the race lived in
        launched.append(client)
        runtime._client = client
        return client

    monkeypatch.setattr(runtime, "_launch_client", slow_bridge)

    async def both() -> list[object]:
        return list(await asyncio.gather(*(runtime._ensure_client() for _ in range(4))))

    try:
        clients = runtime._run(both())
        assert len(launched) == 1
        assert all(client is launched[0] for client in clients)
    finally:
        runtime._client = None
        runtime.close()


# --- 8. Poll loops outlive an unexpected error ------------------------------------------


def _loop_survives(node, expect_status) -> None:
    """Fail the first fetch, run a second, and check the thread never died."""
    calls: list[int] = []
    second = threading.Event()

    def fetch() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("unexpected")
        second.set()

    node._fetch_once = fetch
    thread = threading.Thread(target=node._poll_loop, daemon=True)
    thread.start()
    try:
        node._wake.set()
        _wait(lambda: len(calls) >= 1 and not node._wake.is_set(), message="the first poll")
        assert thread.is_alive()
        assert expect_status(_drain(node))
        node._wake.set()
        assert second.wait(5.0), "the loop stopped after the first failure"
    finally:
        node._stop.set()
        node._wake.set()
        thread.join(timeout=2.0)


@pytest.mark.usefixtures("offline_preview")
def test_the_issue_selector_poll_loop_survives_a_failed_fetch() -> None:
    import issue_selector_app as app

    node = app.IssueSelector()
    _loop_survives(
        node,
        lambda items: any(
            item[0] == "status" and "Poll failed" in item[1] for item in items
        ),
    )


@pytest.mark.usefixtures("offline_preview")
def test_the_branch_selector_poll_loop_survives_a_failed_fetch(monkeypatch) -> None:
    import branch_selector_app as app

    monkeypatch.setattr(app.BranchSelector, "_connect_redis", lambda self: None)
    node = app.BranchSelector()
    _loop_survives(
        node,
        lambda items: any(
            item[0] == "status" and "Poll failed" in item[1] for item in items
        ),
    )


@pytest.mark.usefixtures("offline_preview")
def test_the_merge_resolver_poll_loop_survives_a_failed_fetch(monkeypatch) -> None:
    import merge_resolver_app as app

    monkeypatch.setattr(app.MergeResolver, "_connect_redis", lambda self: None)
    node = app.MergeResolver()
    _loop_survives(
        node,
        lambda items: any(
            item[0] == "status" and "Poll failed" in item[1] for item in items
        ),
    )


# --- 9. Shutdown closes Redis -------------------------------------------------------------


@pytest.mark.parametrize("module_name", ["issue_selector_app", "branch_selector_app", "merge_resolver_app"])
@pytest.mark.usefixtures("offline_preview")
def test_a_dispatcher_closes_its_redis_client_on_shutdown(module_name, monkeypatch) -> None:
    import importlib

    module = importlib.import_module(module_name)
    cls = {
        "issue_selector_app": "IssueSelector",
        "branch_selector_app": "BranchSelector",
        "merge_resolver_app": "MergeResolver",
    }[module_name]
    monkeypatch.setattr(getattr(module, cls), "_connect_redis", lambda self: None)
    node = getattr(module, cls)()
    client = _Recorder()
    node._redis = client
    node.shutdown()
    assert client.closed == 1
    assert node._redis is None
