"""CloudRemote: same cloud agent, launched onto a machine the dropdown names.

The runtime is ``FakeCloudFactory``. Listing workers is a callable, so nothing
here talks to Cursor or opens a pull request.
"""

from __future__ import annotations

import pytest
from conftest import TEST_SINK_ID
from megadesk_contracts.wire import cloud as cloud_wire
from megadesk_contracts.wire import remote as remote_wire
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
def cloud_remote(redis_client, fake_cloud_factory):
    from CloudRemoteManager.manager import CloudRemoteManager

    manager = CloudRemoteManager(
        redis=redis_client,
        runtime=fake_cloud_factory,
        sink_id=SINK,
        machines=lambda: ["devbox", "laptop"],
        machine_poll_interval=0,
        consumer="test-cloud-remote",
        run_poll_interval=0.0,
        retry_delay=0.0,
    )
    manager.ensure_group()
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


@pytest.mark.redis
def test_an_order_waits_until_a_machine_is_selected(
    cloud_remote, fake_cloud_factory, redis_client
) -> None:
    place_order(redis_client, sink_id=SINK)

    assert cloud_remote.poll_orders() == 0
    assert fake_cloud_factory.launches == []
    assert cloud_remote.pending_count == 1

    _target(redis_client, SINK, "devbox")
    assert cloud_remote.poll_orders() == 1
    assert fake_cloud_factory.launches[0]["machine"] == "devbox"
    assert cloud_remote.pending_count == 0


@pytest.mark.redis
@pytest.mark.redis
def test_a_restart_launches_an_order_that_was_waiting(
    redis_client, fake_cloud_factory
) -> None:
    from CloudRemoteManager.manager import CloudRemoteManager

    place_order(redis_client, sink_id=SINK)
    store_order(redis_client, title="unscoped ticket")
    first = CloudRemoteManager(
        redis=redis_client,
        runtime=fake_cloud_factory,
        sink_id=SINK,
        machines=lambda: ["devbox"],
        machine_poll_interval=10_000,
        run_poll_interval=0.0,
        retry_delay=0.0,
    )
    first.ensure_group()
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
    cloud_remote, fake_cloud_factory, redis_client
) -> None:
    _target(redis_client, SINK, "laptop")
    order_id = place_order(redis_client, sink_id=SINK)

    assert cloud_remote.poll_once() == 1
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
    cloud_remote, fake_cloud_factory, redis_client
) -> None:
    _target(redis_client, SINK, "devbox")
    first = place_order(redis_client, sink_id=SINK, title="first ticket")
    place_order(redis_client, sink_id=SINK, title="second ticket")

    assert cloud_remote.poll_orders() == 1
    assert [row["title"] for row in fake_cloud_factory.launches] == ["first ticket"]
    assert fake_cloud_factory.launches[0]["machine"] == "devbox"
    assert cloud_remote.pending_count == 1
    assert cloud_remote.run_for_order(first) is not None

    runs = list(redis_client.scan_iter(match="REMOTERUN:*"))
    assert len(runs) == 1
    assert redis_client.hget(runs[0], "order_id") == first
    assert redis_client.hget(runs[0], "status") == remote_wire.STATUS_RUNNING


@pytest.mark.redis
def test_a_queued_run_on_the_machine_holds_the_order(
    cloud_remote, fake_cloud_factory, redis_client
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

    assert cloud_remote.poll_orders() == 0
    assert fake_cloud_factory.launches == []
    assert cloud_remote.pending_count == 1


@pytest.mark.redis
def test_finishing_the_agent_launches_the_next_order(
    cloud_remote, fake_cloud_factory, redis_client
) -> None:
    fake_cloud_factory.polls_before_finish = 0
    _target(redis_client, SINK, "devbox")
    place_order(redis_client, sink_id=SINK, title="first ticket")
    place_order(redis_client, sink_id=SINK, title="second ticket")

    assert cloud_remote.poll_orders() == 1
    assert cloud_remote.poll_runs() == 1
    first_id = fake_cloud_factory.launches[0]["agent_id"]
    handed_off = redis_client.hgetall(remote_wire.remoterun_key(first_id))
    assert handed_off["status"] == remote_wire.STATUS_RUNNING
    assert "/pull/" in handed_off["pr_url"]

    assert cloud_remote.poll_orders() == 1
    assert [row["title"] for row in fake_cloud_factory.launches] == [
        "first ticket",
        "second ticket",
    ]
    assert all(row["machine"] == "devbox" for row in fake_cloud_factory.launches)
    assert cloud_remote.pending_count == 0


@pytest.mark.redis
def test_an_agent_error_launches_the_next_order(
    cloud_remote, fake_cloud_factory, redis_client
) -> None:
    fake_cloud_factory.run_error = "the device did not answer"
    fake_cloud_factory.polls_before_finish = 0
    _target(redis_client, SINK, "devbox")
    place_order(redis_client, sink_id=SINK, title="first ticket")
    place_order(redis_client, sink_id=SINK, title="second ticket")

    assert cloud_remote.poll_orders() == 1
    assert cloud_remote.poll_runs() == 1
    first_id = fake_cloud_factory.launches[0]["agent_id"]
    assert (
        redis_client.hget(remote_wire.remoterun_key(first_id), "status")
        == remote_wire.STATUS_ERROR
    )

    assert cloud_remote.poll_orders() == 1
    assert fake_cloud_factory.launches[1]["title"] == "second ticket"
    assert fake_cloud_factory.launches[1]["machine"] == "devbox"
    assert cloud_remote.pending_count == 0


@pytest.mark.redis
def test_aborting_the_agent_launches_the_next_order(
    cloud_remote, fake_cloud_factory, redis_client
) -> None:
    _target(redis_client, SINK, "devbox")
    place_order(redis_client, sink_id=SINK, title="first ticket")
    place_order(redis_client, sink_id=SINK, title="second ticket")

    assert cloud_remote.poll_orders() == 1
    agent_id = fake_cloud_factory.launches[0]["agent_id"]
    assert cloud_remote.cancel(agent_id) is True
    assert (
        redis_client.hget(remote_wire.remoterun_key(agent_id), "status")
        == remote_wire.STATUS_CANCELLED
    )

    assert cloud_remote.poll_orders() == 1
    assert [row["title"] for row in fake_cloud_factory.launches] == [
        "first ticket",
        "second ticket",
    ]
    assert cloud_remote.pending_count == 0


@pytest.mark.redis
def test_an_idle_machine_takes_the_next_order(
    cloud_remote, fake_cloud_factory, redis_client
) -> None:
    _target(redis_client, SINK, "devbox")
    place_order(redis_client, sink_id=SINK, title="first ticket")
    place_order(redis_client, sink_id=SINK, title="second ticket")

    assert cloud_remote.poll_orders() == 1
    first_id = fake_cloud_factory.launches[0]["agent_id"]

    _target(redis_client, SINK, "laptop")
    assert cloud_remote.poll_orders() == 1
    assert fake_cloud_factory.launches[1]["title"] == "second ticket"
    assert fake_cloud_factory.launches[1]["machine"] == "laptop"
    assert cloud_remote.pending_count == 0
    still_running = redis_client.hgetall(remote_wire.remoterun_key(first_id))
    assert still_running["machine"] == "devbox"
    assert still_running["status"] == remote_wire.STATUS_RUNNING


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
    fe = harness.drop("cloud_remote")

    harness.wait_until(
        lambda: fe.items("remote_combo")[:2] == ["devbox", "laptop"],
        message="the machine dropdown to list connected workers",
    )
    assert fe.exists("queue_list")
    assert fe.exists("live_list")
    assert fe.exists("abort_btn")
    assert fe.exists("reject_btn")
    assert fe.exists("work.in")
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
def test_a_failed_machine_read_marks_the_column_labels(harness, redis_client) -> None:
    """The board repaints after the machine list is read. A failed read must stay offline."""
    import dearpygui.dearpygui as dpg
    from cloud_remote_frontend.app import _LIVE
    from megadesk_contracts.chrome import STATUS_WARN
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
    fe = harness.drop("cloud_remote")
    harness.wait_until(
        lambda: fe.items("remote_combo")[:1] == ["devbox"],
        message="the machine dropdown to list the connected worker",
    )
    board = _LIVE[fe.tag_prefix]
    board._redis = _MachineReadFails(board._redis)
    board._poll(force=True)

    assert _rgb(dpg.get_item_configuration(fe.tag("queue_heading")).get("color")) == STATUS_WARN[:3]
    assert dpg.get_value(fe.tag("live_heading_tip")) == "offline"
    assert fe.items("remote_combo")[:1] == ["devbox"]
    assert fe.exists("error_lamp")
