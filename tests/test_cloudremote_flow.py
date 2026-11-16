"""CursorRemoteFactory: same cloud agent, launched onto a machine the dropdown names.

The runtime is ``FakeCloudFactory``. Listing workers is a callable, so nothing
here talks to Cursor or opens a pull request.
"""

from __future__ import annotations

import logging

import pytest
from conftest import TEST_SINK_ID
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import remote as remote_wire
from test_cloudfactory_flow import (
    REPO_URL,
    TITLE,
    _rgb,
    place_order,
    shows_ticket,
    store_order,
)

SINK = "remote-sink"


@pytest.fixture
def CursorRemoteFactory(redis_client, fake_cloud_factory):
    from CloudRemoteManager.manager import CloudRemoteManager

    manager = CloudRemoteManager(
        redis=redis_client,
        runtime=fake_cloud_factory,
        sink_id=SINK,
        machines=lambda: ["devbox", "laptop"],
        machine_poll_interval=0,
        run_poll_interval=0.0,
        retry_delay=0.0,
    )
    manager.ensure_listen()
    return manager


def _target(redis_client, sink: str, machine: str) -> None:
    redis_client.hset(remote_wire.cloudtarget_key(sink), mapping={"machine": machine})


def test_worker_names_skip_blanks_ids_and_page() -> None:
    from CloudRemoteManager.machines import list_personal_machines, names_from_workers

    assert names_from_workers(
        {
            "workers": [
                {"name": "devbox", "workerId": "a8574fe8-248e-424a-a078-7584a2b93724"},
                {"name": ""},
                {"name": "a8574fe8-248e-424a-a078-7584a2b93724"},
                {"name": "devbox"},
            ]
        }
    ) == ["devbox"]

    pages = [
        {
            "workers": [{"name": "devbox"}, {"name": ""}],
            "nextPageToken": "next",
        },
        {"workers": [{"name": "laptop"}, {"name": "devbox"}]},
    ]

    def fetch(url, query, key):
        assert "private-workers" in url
        assert query["scope"] == "personal"
        assert key == "secret"
        if query.get("pageToken") == "next":
            return pages[1]
        return pages[0]

    assert list_personal_machines(api_key="secret", fetch=fetch) == ["devbox", "laptop"]
    assert list_personal_machines(api_key="") == []


def test_a_workers_timeout_is_one_line_and_keeps_the_last_list(caplog) -> None:
    """A timed-out workers poll must not dump the urllib traceback.

    Session 2026-10-10T21-18-33Z wrote about 40 lines each time
    ``refresh_machines`` hit ``exc_info=True`` on that chained timeout.
    """
    from CloudRemoteManager.manager import CloudRemoteManager

    class _Redis:
        def __init__(self) -> None:
            self.store: dict[tuple[str, str], str] = {}

        def hset(self, key: str, mapping: dict | None = None, **_kwargs: object) -> None:
            for field, value in (mapping or {}).items():
                self.store[(key, str(field))] = str(value)

        def hget(self, key: str, field: str) -> str | None:
            return self.store.get((key, field))

    manager = CloudRemoteManager(
        redis=_Redis(),
        runtime=object(),
        sink_id=SINK,
        machines=lambda: ["devbox"],
        machine_poll_interval=0,
    )
    assert manager.refresh_machines(force=True) == ["devbox"]

    def timed_out() -> list[str]:
        raise RuntimeError("Cursor workers unreachable: timed out")

    manager._list_machines = timed_out
    with caplog.at_level(logging.WARNING, logger="CursorRemoteFactory.manager"):
        assert manager.refresh_machines(force=True) == ["devbox"]
    assert len(caplog.records) == 1
    record = caplog.records[0]
    assert record.exc_info is None
    assert record.getMessage() == (
        "Could not list local machines: Cursor workers unreachable: timed out"
    )
    assert "Traceback" not in caplog.text


@pytest.mark.redis
def test_an_order_waits_until_a_machine_is_selected(
    CursorRemoteFactory, fake_cloud_factory, redis_client
) -> None:
    place_order(redis_client, sink_id=SINK)

    assert CursorRemoteFactory.poll_orders() == 0
    assert fake_cloud_factory.launches == []
    assert CursorRemoteFactory.pending_count == 1

    _target(redis_client, SINK, "devbox")
    assert CursorRemoteFactory.poll_orders() == 1
    assert fake_cloud_factory.launches[0]["machine"] == "devbox"
    assert CursorRemoteFactory.pending_count == 0


@pytest.mark.redis
@pytest.mark.redis
def test_a_restart_launches_an_order_that_was_waiting(
    redis_client, fake_cloud_factory
) -> None:
    from CloudRemoteManager.manager import CloudRemoteManager

    first = CloudRemoteManager(
        redis=redis_client,
        runtime=fake_cloud_factory,
        sink_id=SINK,
        machines=lambda: ["devbox"],
        machine_poll_interval=10_000,
        run_poll_interval=0.0,
        retry_delay=0.0,
    )
    # An order only reaches a sink somebody listens on (dispatch_work refuses
    # to report anything else as delivered), so the first run is subscribed.
    first.ensure_listen()
    place_order(redis_client, sink_id=SINK)
    store_order(redis_client, title="unscoped ticket")
    assert first.poll_orders() == 0
    assert fake_cloud_factory.launches == []

    _target(redis_client, SINK, "devbox")
    restarted = CloudRemoteManager(
        redis=redis_client,
        runtime=fake_cloud_factory,
        sink_id=SINK,
        machines=lambda: ["devbox"],
        machine_poll_interval=10_000,
        run_poll_interval=0.0,
        retry_delay=0.0,
    )
    assert restarted.poll_orders() == 1
    assert len(fake_cloud_factory.launches) == 1
    assert fake_cloud_factory.launches[0]["machine"] == "devbox"
    assert fake_cloud_factory.launches[0]["title"] != "unscoped ticket"


def test_a_launch_is_registered_on_remoterun_not_cloudrun(
    CursorRemoteFactory, fake_cloud_factory, redis_client
) -> None:
    _target(redis_client, SINK, "laptop")
    order_id = place_order(redis_client, sink_id=SINK)

    assert CursorRemoteFactory.poll_once() == 1
    launch = fake_cloud_factory.launches[0]
    assert launch["machine"] == "laptop"

    remote_keys = list(redis_client.scan_iter(match="REMOTERUN:*"))
    cloud_keys = list(redis_client.scan_iter(match="CLOUDRUN:*"))
    assert len(remote_keys) == 1
    assert cloud_keys == []
    fields = redis_client.hgetall(remote_keys[0])
    assert fields["order_id"] == order_id
    assert fields["machine"] == "laptop"
    assert fields["status"] == remote_wire.STATUS_RUNNING

    names = redis_client.hget(remote_wire.CLOUDMACHINES_KEY, "names")
    assert remote_wire.parse_machine_names(names) == ["devbox", "laptop"]


@pytest.mark.redis
def test_cloud_factory_does_not_follow_a_machine_agent(redis_client, fake_cloud_factory) -> None:
    from CloudFactoryManager.manager import CloudFactoryManager

    redis_client.hset(
        remote_wire.remoterun_key("bc-remote01"),
        mapping=remote_wire.remoterun_fields(
            order_id=cloud_wire.new_order_id(),
            repo_url=REPO_URL,
            title=TITLE,
            status=remote_wire.STATUS_RUNNING,
            machine="devbox",
        ),
    )
    factory = CloudFactoryManager(
        redis=redis_client,
        runtime=fake_cloud_factory,
        sink_id=TEST_SINK_ID,
        run_poll_interval=0.0,
    )
    assert factory.live_runs() == []


@pytest.mark.redis
def test_one_machine_launches_one_order_and_holds_the_next(
    CursorRemoteFactory, fake_cloud_factory, redis_client
) -> None:
    _target(redis_client, SINK, "devbox")
    first = place_order(redis_client, sink_id=SINK, title="first ticket")
    place_order(redis_client, sink_id=SINK, title="second ticket")

    assert CursorRemoteFactory.poll_orders() == 1
    assert [row["title"] for row in fake_cloud_factory.launches] == ["first ticket"]
    assert fake_cloud_factory.launches[0]["machine"] == "devbox"
    assert CursorRemoteFactory.pending_count == 1
    assert CursorRemoteFactory.run_for_order(first) is not None

    runs = list(redis_client.scan_iter(match="REMOTERUN:*"))
    assert len(runs) == 1
    assert redis_client.hget(runs[0], "order_id") == first
    assert redis_client.hget(runs[0], "status") == remote_wire.STATUS_RUNNING


@pytest.mark.redis
def test_a_queued_run_on_the_machine_holds_the_order(
    CursorRemoteFactory, fake_cloud_factory, redis_client
) -> None:
    redis_client.hset(
        remote_wire.remoterun_key("bc-queued01"),
        mapping=remote_wire.remoterun_fields(
            order_id=cloud_wire.new_order_id(),
            repo_url=REPO_URL,
            title="already queued",
            status=remote_wire.STATUS_QUEUED,
            machine="devbox",
        ),
    )
    _target(redis_client, SINK, "devbox")
    place_order(redis_client, sink_id=SINK, title="waiting ticket")

    assert CursorRemoteFactory.poll_orders() == 0
    assert fake_cloud_factory.launches == []
    assert CursorRemoteFactory.pending_count == 1


@pytest.mark.redis
def test_finishing_the_agent_launches_the_next_order(
    CursorRemoteFactory, fake_cloud_factory, redis_client
) -> None:
    fake_cloud_factory.polls_before_finish = 0
    _target(redis_client, SINK, "devbox")
    first = place_order(redis_client, sink_id=SINK, title="first ticket")
    place_order(redis_client, sink_id=SINK, title="second ticket")

    assert CursorRemoteFactory.poll_orders() == 1
    assert CursorRemoteFactory.poll_runs() == 1
    first_id = fake_cloud_factory.launches[0]["agent_id"]
    assert not redis_client.exists(remote_wire.remoterun_key(first_id))
    handed_off = redis_client.hgetall(remote_wire.cloudsettled_key(first))
    assert handed_off["status"] == remote_wire.STATUS_FINISHED
    assert "/pull/" in handed_off["pr_url"]

    assert CursorRemoteFactory.poll_orders() == 1
    assert [row["title"] for row in fake_cloud_factory.launches] == [
        "first ticket",
        "second ticket",
    ]
    assert all(row["machine"] == "devbox" for row in fake_cloud_factory.launches)
    assert CursorRemoteFactory.pending_count == 0


@pytest.mark.redis
def test_an_agent_error_launches_the_next_order(
    CursorRemoteFactory, fake_cloud_factory, redis_client
) -> None:
    fake_cloud_factory.run_error = "the device did not answer"
    fake_cloud_factory.polls_before_finish = 0
    _target(redis_client, SINK, "devbox")
    first = place_order(redis_client, sink_id=SINK, title="first ticket")
    place_order(redis_client, sink_id=SINK, title="second ticket")

    assert CursorRemoteFactory.poll_orders() == 1
    assert CursorRemoteFactory.poll_runs() == 1
    first_id = fake_cloud_factory.launches[0]["agent_id"]
    assert not redis_client.exists(remote_wire.remoterun_key(first_id))
    assert (
        redis_client.hget(remote_wire.cloudsettled_key(first), "status")
        == remote_wire.STATUS_ERROR
    )

    assert CursorRemoteFactory.poll_orders() == 1
    assert fake_cloud_factory.launches[1]["title"] == "second ticket"
    assert fake_cloud_factory.launches[1]["machine"] == "devbox"
    assert CursorRemoteFactory.pending_count == 0


@pytest.mark.redis
def test_aborting_the_agent_launches_the_next_order(
    CursorRemoteFactory, fake_cloud_factory, redis_client
) -> None:
    _target(redis_client, SINK, "devbox")
    first = place_order(redis_client, sink_id=SINK, title="first ticket")
    place_order(redis_client, sink_id=SINK, title="second ticket")

    assert CursorRemoteFactory.poll_orders() == 1
    agent_id = fake_cloud_factory.launches[0]["agent_id"]
    assert CursorRemoteFactory.cancel(agent_id) is True
    assert not redis_client.exists(remote_wire.remoterun_key(agent_id))
    assert (
        redis_client.hget(remote_wire.cloudsettled_key(first), "status")
        == remote_wire.STATUS_CANCELLED
    )

    assert CursorRemoteFactory.poll_orders() == 1
    assert [row["title"] for row in fake_cloud_factory.launches] == [
        "first ticket",
        "second ticket",
    ]
    assert CursorRemoteFactory.pending_count == 0


@pytest.mark.redis
def test_an_idle_machine_takes_the_next_order(
    CursorRemoteFactory, fake_cloud_factory, redis_client
) -> None:
    _target(redis_client, SINK, "devbox")
    place_order(redis_client, sink_id=SINK, title="first ticket")
    place_order(redis_client, sink_id=SINK, title="second ticket")

    assert CursorRemoteFactory.poll_orders() == 1
    first_id = fake_cloud_factory.launches[0]["agent_id"]

    _target(redis_client, SINK, "laptop")
    assert CursorRemoteFactory.poll_orders() == 1
    assert fake_cloud_factory.launches[1]["title"] == "second ticket"
    assert fake_cloud_factory.launches[1]["machine"] == "laptop"
    assert CursorRemoteFactory.pending_count == 0
    still_running = redis_client.hgetall(remote_wire.remoterun_key(first_id))
    assert still_running["machine"] == "devbox"
    assert still_running["status"] == remote_wire.STATUS_RUNNING


class _FailOnce:
    """First launch never starts; every later launch uses the fake runtime."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.calls = 0

    def launch(self, order):
        self.calls += 1
        if self.calls == 1:
            from samdesk_contracts import AgentStartupError

            raise AgentStartupError("worker busy", retryable=True, retry_after=30)
        return self._inner.launch(order)

    def poll(self, run_key):
        return self._inner.poll(run_key)

    def cancel(self, run_key):
        return self._inner.cancel(run_key)


@pytest.mark.redis
def test_a_retrying_order_keeps_its_place(
    CursorRemoteFactory, fake_cloud_factory, redis_client
) -> None:
    CursorRemoteFactory._runtime = _FailOnce(fake_cloud_factory)
    _target(redis_client, SINK, "devbox")
    place_order(redis_client, sink_id=SINK, title="first ticket")
    place_order(redis_client, sink_id=SINK, title="second ticket")

    assert CursorRemoteFactory.poll_orders() == 0
    assert fake_cloud_factory.launches == []
    assert CursorRemoteFactory.pending_count == 2

    CursorRemoteFactory._blocked_until = {order_id: 0.0 for order_id in CursorRemoteFactory._blocked_until}
    assert CursorRemoteFactory.poll_orders() == 1
    assert [row["title"] for row in fake_cloud_factory.launches] == ["first ticket"]
    assert CursorRemoteFactory.pending_count == 1


@pytest.mark.redis
def test_cancelling_a_retrying_order_launches_the_next(
    CursorRemoteFactory, fake_cloud_factory, redis_client
) -> None:
    """A cancel during backoff must leave the head, or the line never moves."""
    CursorRemoteFactory._runtime = _FailOnce(fake_cloud_factory)
    _target(redis_client, SINK, "devbox")
    first = place_order(redis_client, sink_id=SINK, title="first ticket")
    place_order(redis_client, sink_id=SINK, title="second ticket")

    assert CursorRemoteFactory.poll_orders() == 0
    assert fake_cloud_factory.launches == []
    assert CursorRemoteFactory.pending_count == 2

    redis_client.xadd(
        cloud_wire.CLOUDFINISHED_STREAM,
        cloud_wire.cloudfinished_fields(
            order_id=first, status=cloud_wire.STATUS_CANCELLED
        ),
    )
    assert CursorRemoteFactory.poll_orders() == 0
    assert fake_cloud_factory.launches == []
    assert CursorRemoteFactory.pending_count == 1

    assert CursorRemoteFactory.poll_orders() == 1
    assert [row["title"] for row in fake_cloud_factory.launches] == ["second ticket"]
    assert CursorRemoteFactory.pending_count == 0
    assert redis_client.lrange(remote_wire.cloudqueue_key(SINK), 0, -1) == []


@pytest.mark.redis
def test_a_startup_failure_lets_the_next_order_launch(
    CursorRemoteFactory, fake_cloud_factory, redis_client
) -> None:
    fake_cloud_factory.startup_error = "the worker refused"
    _target(redis_client, SINK, "devbox")
    place_order(redis_client, sink_id=SINK, title="first ticket")
    place_order(redis_client, sink_id=SINK, title="second ticket")

    assert CursorRemoteFactory.poll_orders() == 0
    assert fake_cloud_factory.launches == []
    assert CursorRemoteFactory.pending_count == 1

    fake_cloud_factory.startup_error = ""
    assert CursorRemoteFactory.poll_orders() == 1
    assert [row["title"] for row in fake_cloud_factory.launches] == ["second ticket"]
    assert CursorRemoteFactory.pending_count == 0


@pytest.mark.redis
def test_the_launch_keeps_the_machine_that_was_free(
    CursorRemoteFactory, fake_cloud_factory, redis_client
) -> None:
    redis_client.hset(
        remote_wire.remoterun_key("bc-laptop01"),
        mapping=remote_wire.remoterun_fields(
            order_id=cloud_wire.new_order_id(),
            repo_url=REPO_URL,
            title="already on the laptop",
            status=remote_wire.STATUS_RUNNING,
            machine="laptop",
        ),
    )
    calls = {"n": 0}

    def flip() -> str:
        calls["n"] += 1
        return "devbox" if calls["n"] == 1 else "laptop"

    CursorRemoteFactory.selected_machine = flip  # type: ignore[method-assign]
    place_order(redis_client, sink_id=SINK, title="first ticket")

    assert CursorRemoteFactory.poll_orders() == 1
    assert fake_cloud_factory.launches[0]["machine"] == "devbox"
    assert CursorRemoteFactory.pending_count == 0
    laptop = redis_client.hgetall(remote_wire.remoterun_key("bc-laptop01"))
    assert laptop["status"] == remote_wire.STATUS_RUNNING


@pytest.mark.redis
def test_a_restart_keeps_arrival_order(redis_client, fake_cloud_factory) -> None:
    from CloudRemoteManager.manager import CloudRemoteManager

    waiting = CloudRemoteManager(
        redis=redis_client,
        runtime=fake_cloud_factory,
        sink_id=SINK,
        machines=lambda: ["devbox"],
        machine_poll_interval=10_000,
        run_poll_interval=0.0,
        retry_delay=0.0,
    )
    waiting.ensure_listen()
    ids = [
        place_order(redis_client, sink_id=SINK, title=title)
        for title in ("first ticket", "second ticket", "third ticket")
    ]
    assert waiting.poll_orders() == 0
    assert redis_client.lrange(remote_wire.cloudqueue_key(SINK), 0, -1) == ids
    assert fake_cloud_factory.launches == []

    # The recovered order is the CLOUDQUEUE order, not whatever a scan returns.
    _target(redis_client, SINK, "devbox")
    restarted = CloudRemoteManager(
        redis=redis_client,
        runtime=fake_cloud_factory,
        sink_id=SINK,
        machines=lambda: ["devbox"],
        machine_poll_interval=10_000,
        run_poll_interval=0.0,
        retry_delay=0.0,
    )
    assert restarted.poll_orders() == 1
    assert [row["title"] for row in fake_cloud_factory.launches] == ["first ticket"]
    assert restarted.pending_count == 2


@pytest.mark.redis
def test_a_cloud_vm_does_not_show_up_as_a_remote_run(redis_client, fake_cloud_factory) -> None:
    from CloudRemoteManager.manager import CloudRemoteManager

    redis_client.hset(
        cloud_wire.cloudrun_key("bc-cloud01"),
        mapping=cloud_wire.cloudrun_fields(
            order_id=cloud_wire.new_order_id(),
            repo_url=REPO_URL,
            title="cloud ticket",
            status=cloud_wire.STATUS_RUNNING,
        ),
    )
    manager = CloudRemoteManager(
        redis=redis_client,
        runtime=fake_cloud_factory,
        sink_id=SINK,
        machines=lambda: [],
        machine_poll_interval=10_000,
    )
    assert manager.live_runs() == []


@pytest.mark.canvas
@pytest.mark.redis
def test_the_dropdown_picks_a_machine_and_ignores_cursor_vms(
    harness, redis_client
) -> None:
    redis_client.hset(
        remote_wire.CLOUDMACHINES_KEY,
        mapping={"names": remote_wire.machine_names_json(["devbox", "laptop"])},
    )
    order_id = store_order(redis_client, title="remote ticket")
    redis_client.hset(
        remote_wire.remoterun_key("bc-remote01"),
        mapping=remote_wire.remoterun_fields(
            order_id=order_id,
            repo_url=REPO_URL,
            title="remote ticket",
            status=remote_wire.STATUS_RUNNING,
            machine="devbox",
        ),
    )
    redis_client.hset(
        cloud_wire.cloudrun_key("bc-cloud01"),
        mapping=cloud_wire.cloudrun_fields(
            order_id=cloud_wire.new_order_id(),
            repo_url=REPO_URL,
            title="cloud ticket",
            status=cloud_wire.STATUS_RUNNING,
        ),
    )
    fe = harness.drop("CursorRemoteFactory")

    harness.wait_until(
        lambda: fe.items("remote_combo")[:2] == ["devbox", "laptop"],
        message="the machine dropdown to list connected workers",
    )
    assert fe.exists("queue_list")
    assert fe.exists("live_list")
    assert fe.exists("abort_btn")
    assert fe.exists("reject_btn")
    assert fe.exists("where.in")
    assert fe.exists("error_lamp")

    fe.select("remote_combo", "laptop")
    assert (
        redis_client.hget(remote_wire.cloudtarget_key(fe.member_id), "machine")
        == "laptop"
    )
    from cloud_remote_frontend.app import read_parameters

    assert read_parameters(fe.tag_prefix)["MACHINE"] == "laptop"

    harness.wait_until(
        lambda: shows_ticket(fe, "live", "remote ticket"),
        message="the machine agent to appear in the running column",
    )
    assert not shows_ticket(fe, "live", "cloud ticket")
    assert not shows_ticket(fe, "queue", "remote ticket")
    harness.screenshot("cloud-remote-board")


@pytest.mark.canvas
@pytest.mark.redis
def test_the_queue_lists_cloudqueue_order(harness, redis_client) -> None:
    first = store_order(redis_client, title="first ticket")
    second = store_order(redis_client, title="second ticket")
    fe = harness.drop("CursorRemoteFactory")
    # Insertion order is first, then second. The held line is the reverse.
    redis_client.rpush(remote_wire.cloudqueue_key(fe.member_id), second, first)

    def queue_ids() -> list[str]:
        import dearpygui.dearpygui as dpg

        parent = fe.tag("queue_list")
        prefix = f"{fe.tag_prefix}::queue_row_"
        found: list[str] = []
        for child in dpg.get_item_children(parent, slot=1) or []:
            alias = str(dpg.get_item_alias(child) or "")
            if alias.startswith(prefix):
                found.append(alias[len(prefix) :])
        return found

    harness.wait_until(
        lambda: queue_ids() == [second, first],
        message="the queue to list the older ticket first",
    )


@pytest.mark.redis
def test_a_cancel_outside_the_stream_is_not_relaunched(
    CursorRemoteFactory, fake_cloud_factory, redis_client
) -> None:
    _target(redis_client, SINK, "devbox")
    order_id = place_order(redis_client, sink_id=SINK, title="already cancelled")
    remote_wire.publish_finished(
        redis_client,
        remote_wire.cloudfinished_fields(
            order_id=order_id, status=remote_wire.STATUS_CANCELLED
        ),
        stream=False,
    )

    assert CursorRemoteFactory.poll_orders() == 0
    assert fake_cloud_factory.launches == []
    assert CursorRemoteFactory.settled_order(order_id)["status"] == remote_wire.STATUS_CANCELLED


@pytest.mark.redis
def test_registration_is_queued_until_the_run_id_exists(redis_client) -> None:
    from samdesk_contracts.factory import RunHandle, RunStatus
    from CloudRemoteManager.manager import CloudRemoteManager

    class _Runtime:
        def __init__(self) -> None:
            self.during = ""
            self._hook = None

        def bind_on_agent(self, callback) -> None:
            self._hook = callback

        def launch(self, order):
            _ = order
            assert self._hook is not None
            self._hook("bc-early", "")
            self.during = redis_client.hget(
                remote_wire.remoterun_key("bc-early"), "status"
            )
            return RunHandle(run_key="bc-early", run_id="run-1")

        def poll(self, run_key: str) -> RunStatus:
            _ = run_key
            return RunStatus(status=remote_wire.STATUS_RUNNING)

        def cancel(self, run_key: str) -> None:
            _ = run_key

    runtime = _Runtime()
    manager = CloudRemoteManager(
        redis=redis_client,
        runtime=runtime,
        sink_id=SINK,
        machines=lambda: ["devbox"],
        machine_poll_interval=0,
        run_poll_interval=0.0,
    )
    manager.ensure_listen()
    _target(redis_client, SINK, "devbox")
    place_order(redis_client, sink_id=SINK, title="queued then running")

    assert manager.poll_orders() == 1
    assert runtime.during == remote_wire.STATUS_QUEUED
    assert (
        redis_client.hget(remote_wire.remoterun_key("bc-early"), "status")
        == remote_wire.STATUS_RUNNING
    )


@pytest.mark.canvas
@pytest.mark.redis
def test_a_failed_machine_read_marks_the_column_labels(harness, redis_client) -> None:
    """The board repaints after the machine list is read. A failed read must stay offline."""
    import dearpygui.dearpygui as dpg
    from cloud_remote_frontend.app import _LIVE
    from samdesk_contracts.chrome import STATUS_FAIL
    from redis.exceptions import RedisError

    class _MachineReadFails:
        def __init__(self, client) -> None:
            self._client = client

        def hget(self, key, field):
            _ = key, field
            raise RedisError("lost")

        def __getattr__(self, name):
            return getattr(self._client, name)

    redis_client.hset(
        remote_wire.CLOUDMACHINES_KEY,
        mapping={"names": remote_wire.machine_names_json(["devbox"])},
    )
    fe = harness.drop("CursorRemoteFactory")
    harness.wait_until(
        lambda: fe.items("remote_combo")[:1] == ["devbox"],
        message="the machine dropdown to list the connected worker",
    )
    board = _LIVE[fe.tag_prefix]
    board._redis = _MachineReadFails(board._redis)
    board._poll(force=True)

    assert _rgb(dpg.get_item_configuration(fe.tag("queue_heading")).get("color")) == STATUS_FAIL[:3]
    assert dpg.get_value(fe.tag("live_heading_tip")) == "offline"
    assert dpg.get_value(fe.tag("complete_heading_tip")) == "offline"
    assert fe.items("remote_combo")[:1] == ["devbox"]
    assert fe.exists("error_lamp")


@pytest.mark.canvas
@pytest.mark.redis
def test_remote_api_lists_ids_and_acts_on_them(harness, redis_client, read_stream) -> None:
    """Public methods take the ids their list calls return."""
    from cloud_remote_frontend.app import (
        abort_cloud_agent,
        dismiss_completed_order,
        get_completed_order_status,
        list_available_remote,
        list_completed_orders,
        list_queued_orders,
        list_running_cloud_agents,
        remove_queued_order,
        select_available_remote,
    )

    redis_client.hset(
        remote_wire.CLOUDMACHINES_KEY,
        mapping={"names": remote_wire.machine_names_json(["devbox", "laptop"])},
    )
    queued_id = store_order(redis_client, title="queued ticket")
    running_id = store_order(redis_client, title="running ticket")
    done_id = store_order(redis_client, title="done ticket")
    redis_client.hset(
        remote_wire.remoterun_key("bc-remote01"),
        mapping=remote_wire.remoterun_fields(
            order_id=running_id,
            repo_url=REPO_URL,
            title="running ticket",
            status=remote_wire.STATUS_RUNNING,
            machine="devbox",
        ),
    )
    remote_wire.publish_finished(
        redis_client,
        remote_wire.cloudfinished_fields(
            order_id=done_id,
            status=remote_wire.STATUS_FINISHED,
            agent_id="bc-done01",
            pr_url="https://github.com/acme/widgets/pull/9",
        ),
        stream=False,
    )
    fe = harness.drop("CursorRemoteFactory")

    harness.wait_until(
        lambda: list_queued_orders(fe.tag_prefix) == [queued_id]
        and list_running_cloud_agents(fe.tag_prefix) == [running_id]
        and list_completed_orders(fe.tag_prefix) == [done_id]
        and list_available_remote(fe.tag_prefix) == ["devbox", "laptop"],
        message="the remote board to list order ids and remote ids",
    )
    assert get_completed_order_status(fe.tag_prefix, done_id) == remote_wire.STATUS_FINISHED
    assert get_completed_order_status(fe.tag_prefix, queued_id) == ""
    assert abort_cloud_agent(fe.tag_prefix, "bc-remote01") is False
    assert select_available_remote(fe.tag_prefix, "no-such-remote") is False
    assert select_available_remote(fe.tag_prefix, "laptop") is True
    assert (
        redis_client.hget(remote_wire.cloudtarget_key(fe.member_id), "machine")
        == "laptop"
    )
    assert fe.get("remote_combo") == "laptop"

    assert remove_queued_order(fe.tag_prefix, queued_id) is True
    assert abort_cloud_agent(fe.tag_prefix, running_id) is True
    assert list_queued_orders(fe.tag_prefix) == []
    assert list_running_cloud_agents(fe.tag_prefix) == []
    assert set(list_completed_orders(fe.tag_prefix)) == {queued_id, running_id, done_id}
    assert get_completed_order_status(fe.tag_prefix, queued_id) == remote_wire.STATUS_CANCELLED
    assert get_completed_order_status(fe.tag_prefix, running_id) == remote_wire.STATUS_CANCELLED
    before = [fields for _id, fields in read_stream(remote_wire.CLOUDFINISHED_STREAM)]
    assert dismiss_completed_order(fe.tag_prefix, done_id) is True
    assert dismiss_completed_order(fe.tag_prefix, done_id) is False
    after = [fields for _id, fields in read_stream(remote_wire.CLOUDFINISHED_STREAM)]
    assert after == before
    assert set(list_completed_orders(fe.tag_prefix)) == {queued_id, running_id}


@pytest.mark.canvas
def test_pressing_a_successful_completed_ticket_opens_its_pull_request(
    harness, redis_client, monkeypatch
) -> None:
    """The remote board opens a finished pull and leaves a failed one closed."""
    opened: list[str] = []
    monkeypatch.setattr("cloud_factory_frontend.app._launch_browser", opened.append)
    shipped = "https://github.com/acme/widgets/pull/9"
    done_id = store_order(redis_client, title="shipped ticket")
    failed_id = store_order(redis_client, title="failed ticket")
    remote_wire.publish_finished(
        redis_client,
        remote_wire.cloudfinished_fields(
            order_id=done_id,
            status=remote_wire.STATUS_FINISHED,
            agent_id="bc-done01",
            pr_url=shipped,
        ),
        stream=False,
    )
    remote_wire.publish_finished(
        redis_client,
        remote_wire.cloudfinished_fields(
            order_id=failed_id,
            status=remote_wire.STATUS_ERROR,
            agent_id="bc-fail01",
            pr_url="https://github.com/acme/widgets/pull/8",
        ),
        stream=False,
    )
    fe = harness.drop("CursorRemoteFactory")
    harness.wait_until(
        lambda: shows_ticket(fe, "complete", "shipped ticket")
        and shows_ticket(fe, "complete", "failed ticket"),
        message="finished and failed orders to appear in complete",
    )
    fe.click(f"complete_title_{failed_id}")
    assert opened == []
    fe.click(f"complete_title_{done_id}")
    assert opened == [shipped]
    fe.click(f"complete_title_{done_id}")
    assert opened == [shipped, shipped]
