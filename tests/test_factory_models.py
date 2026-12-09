"""Models of the factories (#502): CursorCloudFactory, CursorRemoteFactory.

Headless: each model runs on a ``samdesk_runtime.ModelHost`` (and, at the end,
in a real ``GraphRunner``) with no Dear PyGui and no canvas, against the fenced
test Redis, as a graph runner hosts it. The back-ends are not started here:
the model only reads what a back-end records (``WORK``, ``CLOUDRUN`` /
``REMOTERUN``, ``CLOUDSETTLED``, ``CLOUDFINISHED``, ``CLOUDQUEUE``,
``CLOUDMACHINES``) and writes what the board always wrote (``CLOUDFINISHED``
for a remove or an abort, ``CLOUDTARGET``). No cloud agent is launched.

The canvas still hosts the same classes through ``samdesk_ui.hosted_model``;
its view tests are the older ``test_cloudfactory_flow``,
``test_cloudremote_flow``, ``test_factory_lamps``, ``test_max_depth`` and
``test_cloud_factory_scale``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from samdesk_contracts.runner import protocol as rp
from samdesk_contracts.runner.io_seam import HostIo
from samdesk_contracts.runner.model import ModelContext, check_model_class
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import remote as remote_wire
from samdesk_contracts.wire import work as work_wire
from samdesk_runtime import ModelHost, Scheduler

from cloud_factory_model import CursorCloudFactoryModel
from cloud_remote_model import CursorRemoteFactoryModel

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"
REPO = "https://github.com/acme/widgets"

MODELS = {
    "CursorCloudFactory": CursorCloudFactoryModel,
    "CursorRemoteFactory": CursorRemoteFactoryModel,
}

# The poll every test drives: short, so a test does not wait on production cadence.
FAST = "0.05"


def _wait(predicate, timeout: float = 10.0, step: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def store_order(
    client, member_id: str = "", *, title: str = "Fix the lamp", issue: str = ""
) -> str:
    """A WORK hash as a stage leaves it (no publish: nothing launches)."""
    order_id = work_wire.new_order_id()
    contract = {
        "order_id": order_id,
        "repo_url": REPO,
        "title": title,
        "instructions": "Fix it.",
    }
    if member_id:
        contract["input_id"] = member_id
    if issue:
        contract["issue"] = issue
    client.hset(work_wire.work_key(order_id), mapping=work_wire.stringify_work(contract))
    return order_id


def seed_cloud_run(client, order_id: str, agent_id: str = "bc-run01", **extra: Any) -> str:
    client.hset(
        cloud_wire.cloudrun_key(agent_id),
        mapping=cloud_wire.cloudrun_fields(
            order_id=order_id,
            repo_url=REPO,
            title=extra.pop("title", "running ticket"),
            status=extra.pop("status", cloud_wire.STATUS_RUNNING),
            **extra,
        ),
    )
    return agent_id


def seed_remote_run(client, order_id: str, agent_id: str = "bc-remote01") -> str:
    client.hset(
        remote_wire.remoterun_key(agent_id),
        mapping=remote_wire.remoterun_fields(
            order_id=order_id,
            repo_url=REPO,
            title="remote ticket",
            status=remote_wire.STATUS_RUNNING,
            machine="devbox",
        ),
    )
    return agent_id


def finished(client) -> list[dict[str, str]]:
    return [fields for _id, fields in client.xrange(cloud_wire.CLOUDFINISHED_STREAM)]


@pytest.fixture
def host(redis_client, monkeypatch):
    import cloud_factory_model
    import cloud_remote_model

    for module in (cloud_factory_model, cloud_remote_model):
        monkeypatch.setattr(module, "POLL_INTERVAL_SEC", float(FAST))
    scheduler = Scheduler(name="factories")
    yield ModelHost("factories", scheduler, redis_url=os.environ["REDIS_URL"])
    scheduler.close()


def _run(host: ModelHost, predicate, timeout: float = 10.0) -> None:
    assert host.scheduler.run_until(predicate, timeout=timeout)


# --- the contract --------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(MODELS))
def test_every_model_fits_the_contract(name: str) -> None:
    cls = MODELS[name]
    assert check_model_class(cls) == []
    assert cls.node_name == name
    assert issubclass(cls, HostIo)


@pytest.mark.parametrize("name", sorted(MODELS))
def test_the_model_declares_the_same_pins_and_actions_as_the_view(name: str) -> None:
    from samdesk_contracts.discovery import node_module

    entry = node_module(name)
    spec = entry.get_model_spec()
    assert spec.name == name and spec.model is MODELS[name]
    actions = __import__(f"{entry.__name__.removesuffix('_node')}_actions")
    assert spec.model.pins == actions.PINS
    assert spec.model.actions == actions.ACTIONS


@pytest.mark.parametrize("name", sorted(MODELS))
def test_the_back_end_listens_so_the_model_is_not_a_sink(name: str) -> None:
    """``WORK:<member_id>`` is the back-end's: a model subscriber would hide a dead one."""
    cls = MODELS[name]
    assert not cls.address_sink
    assert cls.backends == (name,)


@pytest.mark.parametrize(
    ("name", "parameters"),
    [
        ("CursorCloudFactory", {}),
        ("CursorCloudFactory", {"MAX_DEPTH": "4"}),
        ("CursorRemoteFactory", {}),
        ("CursorRemoteFactory", {"MACHINE": "devbox", "MAX_DEPTH": "3"}),
    ],
)
def test_the_runner_ensures_what_the_canvas_launches(name: str, parameters: dict) -> None:
    """``backends`` / ``backend_parameters()`` match ``FeSpec`` / ``LAUNCHREQUEST`` and ``BeSpec``."""
    from samdesk_contracts.discovery import node_module

    entry = node_module(name)
    fe = entry.get_fe_spec(parameters)
    be = entry.get_be_spec()

    class Port:
        def changed(self) -> None:
            pass

    model = MODELS[name](ModelContext(graph="g", member_id="m1", port=Port(), parameters=parameters))  # type: ignore[arg-type]
    assert tuple(fe.backends) == model.backends == (be.name,)
    assert dict(fe.backend_parameters or {}) == model.backend_parameters()


def test_loading_the_model_specs_imports_no_dear_pygui() -> None:
    """The runner imports each entry module for ``get_model_spec``; the view stays unloaded."""
    names = sorted(MODELS)
    code = (
        "import sys\n"
        "from samdesk_contracts.discovery import load_model_spec\n"
        "from samdesk_contracts.runner.model import check_model_class\n"
        f"for name in {names!r}:\n"
        "    spec = load_model_spec(name)\n"
        "    assert spec is not None and spec.name == name, name\n"
        "    assert check_model_class(spec.model) == [], name\n"
        "leaked = sorted(m for m in sys.modules if m.split('.')[0] in "
        "{'dearpygui', 'samdesk_ui', 'samdesk_canvas', 'samdesk_engine', "
        "'cloud_factory_frontend', 'cloud_remote_frontend'} or m.endswith('_app'))\n"
        "print(','.join(leaked))\n"
    )
    env = {
        "PYTHONPATH": str(SOURCE / "contracts"),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "SAMDESK_LOGS_ROOT": os.environ.get("SAMDESK_LOGS_ROOT", ""),
    }
    out = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


def test_the_runner_catalog_finds_both_models() -> None:
    from samdesk_runtime.runner.catalog import ModelCatalog

    catalog = ModelCatalog()
    for name, cls in MODELS.items():
        entry = catalog.lookup(name)
        assert entry.model is cls and not entry.failed and entry.problem == "", name


# --- the board, headless -------------------------------------------------------------


def test_the_cloud_board_reads_the_registry_on_its_own_timer(host: ModelHost, redis_client) -> None:
    queued = store_order(redis_client, "fac", title="queued ticket")
    running = store_order(redis_client, "fac", title="running ticket")
    agent = seed_cloud_run(redis_client, running)
    done = store_order(redis_client, "fac", title="done ticket")
    cloud_wire.publish_finished(
        redis_client,
        cloud_wire.cloudfinished_fields(
            order_id=done, status=cloud_wire.STATUS_FINISHED, agent_id="bc-done", pr_url=f"{REPO}/pull/3"
        ),
        stream=False,
    )
    other = store_order(redis_client, "someone-else", title="not ours")
    # A machine agent is the remote board's, not this one's.
    seed_remote_run(redis_client, store_order(redis_client, "fac", title="remote ticket"))

    model = host.add_member("fac", "CursorCloudFactory", CursorCloudFactoryModel).model
    host.start()
    _run(host, lambda: model.polls >= 1)

    snap = host.snapshot("fac")["state"]
    assert [row["order_id"] for row in snap["running"]] == [running]
    assert snap["running"][0]["agent_id"] == agent
    assert [row["order_id"] for row in snap["completed"]] == [done]
    assert snap["completed"][0]["status"] == cloud_wire.STATUS_FINISHED
    ids = {row["order_id"] for row in snap["queued"]}
    assert queued in ids and other not in ids and done not in ids and running not in ids
    assert snap["link_down"] is False

    # The board keeps polling with no view: a new order shows up by itself.
    late = store_order(redis_client, "fac", title="late ticket")
    _run(host, lambda: any(row["order_id"] == late for row in host.call("fac", "LIST_QUEUED_ORDERS")))


def test_an_agent_being_stopped_after_its_pr_stays_in_the_running_list(
    host: ModelHost, redis_client
) -> None:
    """Not completed, and not "running": the board says the stop is pending (#533)."""
    from samdesk_contracts.runner.factory import LIVE_STOPPING_WITH_PR

    order = store_order(redis_client, "fac", title="stopping ticket")
    agent = seed_cloud_run(redis_client, order, title="stopping ticket")
    redis_client.hset(
        cloud_wire.cloudrun_key(agent),
        mapping={
            "cancel_pending": "1",
            "settle": cloud_wire.SETTLE_HANDOFF,
            "settle_url": f"{REPO}/pull/3",
        },
    )

    model = host.add_member("fac", "CursorCloudFactory", CursorCloudFactoryModel).model
    host.start()
    _run(host, lambda: model.polls >= 1)

    snap = host.snapshot("fac")["state"]
    assert [row["order_id"] for row in snap["running"]] == [order]
    assert snap["running"][0]["status"] == LIVE_STOPPING_WITH_PR
    assert snap["completed"] == []
    assert order not in {row["order_id"] for row in snap["queued"]}

    # Once the stop lands the back-end records the outcome and drops the hash.
    cloud_wire.publish_finished(
        redis_client,
        cloud_wire.cloudfinished_fields(
            order_id=order, status=cloud_wire.STATUS_FINISHED, agent_id=agent, pr_url=f"{REPO}/pull/3"
        ),
        stream=False,
    )
    redis_client.delete(cloud_wire.cloudrun_key(agent))
    _run(host, lambda: [r["order_id"] for r in host.snapshot("fac")["state"]["completed"]] == [order])
    assert host.snapshot("fac")["state"]["running"] == []


def test_a_finished_order_whose_agent_started_late_runs_says_so(
    host: ModelHost, redis_client
) -> None:
    """The back-end's watch counts runs it cancelled after finished (#533)."""
    from samdesk_contracts.runner.factory import late_runs_status

    order = store_order(redis_client, "fac", title="late ticket")
    cloud_wire.publish_finished(
        redis_client,
        cloud_wire.cloudfinished_fields(
            order_id=order, status=cloud_wire.STATUS_FINISHED, agent_id="bc-late", pr_url=f"{REPO}/pull/4"
        ),
        stream=False,
    )
    redis_client.hset(
        "CLOUDRUNWATCH:bc-late",
        mapping={"order_id": order, "until": "9999999999", "relapses": "1"},
    )

    model = host.add_member("fac", "CursorCloudFactory", CursorCloudFactoryModel).model
    host.start()
    _run(host, lambda: model.polls >= 1)

    snap = host.snapshot("fac")["state"]
    assert [row["order_id"] for row in snap["completed"]] == [order]
    assert snap["completed"][0]["status"] == late_runs_status(1)
    assert "1 late run" in snap["completed"][0]["status"]
    assert snap["running"] == []


def test_a_completed_cloud_order_lists_its_pr_url_and_issue(host: ModelHost, redis_client) -> None:
    """#461: the row carries the pull request and the issue; both are "" when unknown."""
    handed = store_order(redis_client, "fac", title="handed off", issue="42")
    seed_cloud_run(
        redis_client, handed, agent_id="bc-handed", status=cloud_wire.STATUS_FINISHED,
        pr_url=f"{REPO}/pull/7",
    )
    settled = store_order(redis_client, "fac", title="settled, no issue")
    cloud_wire.publish_finished(
        redis_client,
        cloud_wire.cloudfinished_fields(
            order_id=settled, status=cloud_wire.STATUS_FINISHED, agent_id="bc-s", pr_url=f"{REPO}/pull/8"
        ),
        stream=False,
    )
    failed = store_order(redis_client, "fac", title="failed", issue="9")
    cloud_wire.publish_finished(
        redis_client,
        cloud_wire.cloudfinished_fields(order_id=failed, status=cloud_wire.STATUS_ERROR, agent_id="bc-f"),
        stream=False,
    )
    queued = store_order(redis_client, "fac", title="queued", issue="5")

    host.add_member("fac", "CursorCloudFactory", CursorCloudFactoryModel)
    host.start()
    _run(host, lambda: len(host.call("fac", "LIST_COMPLETED_ORDERS")) == 3)

    rows = {row["order_id"]: row for row in host.call("fac", "LIST_COMPLETED_ORDERS")}
    assert rows[handed]["pr_url"] == f"{REPO}/pull/7" and rows[handed]["issue"] == "42"
    assert rows[handed]["status"] == cloud_wire.STATUS_FINISHED and rows[handed]["title"] == "handed off"
    assert rows[settled]["pr_url"] == f"{REPO}/pull/8" and rows[settled]["issue"] == ""
    assert rows[failed]["pr_url"] == "" and rows[failed]["issue"] == "9"
    assert set(rows[handed]) == {"order_id", "title", "status", "pr_url", "issue"}
    (queued_row,) = [r for r in host.call("fac", "LIST_QUEUED_ORDERS") if r["order_id"] == queued]
    assert queued_row["pr_url"] == "" and queued_row["issue"] == "5"


def test_a_completed_remote_order_lists_its_pr_url_and_issue(host: ModelHost, redis_client) -> None:
    done = store_order(redis_client, "rem", title="remote done", issue="17")
    remote_wire.publish_finished(
        redis_client,
        remote_wire.cloudfinished_fields(
            order_id=done, status=remote_wire.STATUS_FINISHED, agent_id="bc-r", pr_url=f"{REPO}/pull/11"
        ),
        stream=False,
    )
    plain = store_order(redis_client, "rem", title="remote cancelled")
    remote_wire.publish_finished(
        redis_client,
        remote_wire.cloudfinished_fields(order_id=plain, status=remote_wire.STATUS_CANCELLED, agent_id=""),
        stream=False,
    )

    host.add_member("rem", "CursorRemoteFactory", CursorRemoteFactoryModel)
    host.start()
    _run(host, lambda: len(host.call("rem", "list_completed_orders")) == 2)

    rows = {row["order_id"]: row for row in host.call("rem", "list_completed_orders")}
    assert rows[done] == {
        "order_id": done,
        "title": "remote done",
        "status": remote_wire.STATUS_FINISHED,
        "pr_url": f"{REPO}/pull/11",
        "issue": "17",
    }
    assert rows[plain]["pr_url"] == "" and rows[plain]["issue"] == ""
    assert host.call("rem", "get_completed_order_status", {"order_id": done}) == remote_wire.STATUS_FINISHED


def test_remove_abort_and_dismiss(host: ModelHost, redis_client) -> None:
    queued = store_order(redis_client, "fac", title="queued ticket")
    running = store_order(redis_client, "fac", title="running ticket")
    agent = seed_cloud_run(redis_client, running)
    model = host.add_member("fac", "CursorCloudFactory", CursorCloudFactoryModel).model
    host.start()
    _run(host, lambda: model.orders and model.live)

    assert host.call("fac", "REMOVE_QUEUED_ORDER", {"order_id": "nope"}) is False
    assert host.call("fac", "REMOVE_QUEUED_ORDER", {"order_id": queued}) is True
    assert host.call("fac", "ABORT_CLOUD_AGENT", {"agent_id": agent}) is True
    reports = finished(redis_client)
    assert {"order_id": queued, "status": cloud_wire.STATUS_CANCELLED, "agent_id": ""}.items() <= reports[0].items()
    assert reports[1]["order_id"] == running and reports[1]["status"] == cloud_wire.STATUS_ERROR
    assert reports[1]["agent_id"] == agent

    def completed() -> dict[str, str]:
        return {row["order_id"]: row["status"] for row in host.call("fac", "LIST_COMPLETED_ORDERS")}

    _run(host, lambda: completed() == {queued: cloud_wire.STATUS_CANCELLED, running: cloud_wire.STATUS_ERROR})
    assert host.call("fac", "LIST_RUNNING_CLOUD_AGENTS") == []

    before = finished(redis_client)
    assert host.call("fac", "DISMISS_COMPLETED_ORDER", {"order_id": queued}) is True
    assert host.call("fac", "DISMISS_COMPLETED_ORDER", {"order_id": queued}) is False
    host.scheduler.run_for(0.2)
    assert set(completed()) == {running}
    assert finished(redis_client) == before
    assert host.snapshot("fac")["state"]["dismissed"] == [queued]


def test_the_remote_board_orders_the_queue_and_keeps_the_target(host: ModelHost, redis_client) -> None:
    redis_client.hset(
        remote_wire.CLOUDMACHINES_KEY,
        mapping={"names": remote_wire.machine_names_json(["devbox", "laptop"])},
    )
    first = store_order(redis_client, "rem", title="first")
    second = store_order(redis_client, "rem", title="second")
    redis_client.rpush(remote_wire.cloudqueue_key("rem"), second, first)
    running = store_order(redis_client, "rem", title="remote ticket")
    seed_remote_run(redis_client, running)
    # A Cursor VM is the cloud board's.
    seed_cloud_run(redis_client, store_order(redis_client, "rem", title="vm ticket"), agent_id="bc-vm")

    model = host.add_member(
        "rem", "CursorRemoteFactory", CursorRemoteFactoryModel, parameters={"MACHINE": "devbox"}
    ).model
    host.start()
    _run(host, lambda: model.polls >= 1 and model.machines)

    assert host.call("rem", "list_available_remote") == ["devbox", "laptop"]
    assert host.call("rem", "list_running_cloud_agents") == [running]
    assert host.call("rem", "list_queued_orders")[:2] == [second, first]
    # Every poll re-asserts the machine the graph names.
    assert redis_client.hget(remote_wire.cloudtarget_key("rem"), "machine") == "devbox"

    assert host.call("rem", "select_available_remote", {"remote_id": "elsewhere"}) is False
    assert host.call("rem", "select_available_remote", {"remote_id": "laptop"}) is True
    assert redis_client.hget(remote_wire.cloudtarget_key("rem"), "machine") == "laptop"
    assert model.parameters()["MACHINE"] == "laptop"
    assert model.backend_parameters() == {"MACHINE": "laptop"}
    redis_client.hset(remote_wire.cloudtarget_key("rem"), mapping={"machine": "stale"})
    _run(host, lambda: redis_client.hget(remote_wire.cloudtarget_key("rem"), "machine") == "laptop")

    assert host.call("rem", "abort_cloud_agent", {"order_id": running}) is True
    _run(host, lambda: host.call("rem", "get_completed_order_status", {"order_id": running}) == remote_wire.STATUS_ERROR)
    assert finished(redis_client)[-1]["agent_id"] == "bc-remote01"


def test_redis_down_reads_offline_and_clears_the_rows(host: ModelHost, redis_client) -> None:
    store_order(redis_client, "fac")
    model = host.add_member("fac", "CursorCloudFactory", CursorCloudFactoryModel).model
    reports: list[str] = []
    model.report = lambda text, exc: reports.append(text)
    host.start()
    _run(host, lambda: model.orders)

    model.redis_url = "redis://127.0.0.1:1/0"
    model._redis = None
    polls = model.polls
    _run(host, lambda: model.polls > polls)
    snap = host.snapshot("fac")["state"]
    assert snap["link_down"] and snap["has_error"] and snap["queued"] == []
    assert snap["fault"].startswith("Redis unavailable") and reports


def test_state_survives_a_restore() -> None:
    class Port:
        def changed(self) -> None:
            pass

    ctx = ModelContext(graph="g", member_id="rem", port=Port(), parameters={"MACHINE": "devbox"})  # type: ignore[arg-type]
    model = CursorRemoteFactoryModel(ctx)
    model.restore(
        {
            "queued": [{"order_id": "o1", "title": "one", "status": ""}],
            "running": [{"agent_id": "bc-1", "order_id": "o2", "title": "two", "status": "running"}],
            "completed": [{"order_id": "o3", "title": "three", "status": "finished"}],
            "dismissed": ["o4"],
            "machines": ["devbox", "laptop"],
            "unknown": 1,
        }
    )
    again = CursorRemoteFactoryModel(ctx)
    again.restore(json.loads(json.dumps(model.state())))
    assert again.state() == model.state()
    assert again.list_queued_orders() == ["o1"] and again.list_available_remote() == ["devbox", "laptop"]
    empty = CursorCloudFactoryModel(ctx)
    empty.restore({})
    assert empty.state()["queued"] == [] and empty.state()["dismissed"] == []


# --- in a real graph runner -------------------------------------------------------------


def test_a_runner_ensures_the_back_ends_and_serves_the_board(redis_client, tmp_path, monkeypatch) -> None:
    """The runner asks for each factory's back-end with its launch parameters,
    never subscribes ``WORK:<member_id>`` itself, and serves the board's actions."""
    from samdesk_runtime.runner import GraphRunner
    from test_graph_runner import FakeSupervisor, ask, member, record

    import cloud_factory_model
    import cloud_remote_model

    for module in (cloud_factory_model, cloud_remote_model):
        monkeypatch.setattr(module, "POLL_INTERVAL_SEC", float(FAST))
    monkeypatch.setenv("PYTHONPATH", os.environ.get("PYTHONPATH", ""))
    graphs = tmp_path / "graphs"
    graphs.mkdir()
    document = {
        "members": {
            "fac": record("fac", "CursorCloudFactory", parameters={"MAX_DEPTH": "3"}),
            "rem": record("rem", "CursorRemoteFactory", 400, parameters={"MACHINE": "devbox"}),
        },
        "connections": [],
    }
    (graphs / "factories.json").write_text(json.dumps(document), encoding="utf-8")
    queued = store_order(redis_client, "fac", title="queued ticket")

    supervisor = FakeSupervisor(redis_client)
    runner = GraphRunner(
        "factories",
        runner_id=uuid.uuid4().hex,
        redis_url=os.environ["REDIS_URL"],
        graphs_root=graphs,
        supervisor_grace=None,
        hard_exit=False,
        heartbeat_interval=0.5,
    )
    runner.open()
    thread = threading.Thread(target=runner.serve, daemon=True, name="test-runner-factories")
    thread.start()
    try:
        assert _wait(lambda: len(supervisor.requests) == 2, 20)
        ensures = {r.body["member_id"]: r.body for r in supervisor.requests}
        assert {r.op for r in supervisor.requests} == {"ensure"}
        assert ensures["fac"]["endpoint"] == "CursorCloudFactory"
        assert ensures["fac"]["parameters"] == {"MEMBER_ID": "fac"}
        assert ensures["rem"]["endpoint"] == "CursorRemoteFactory"
        assert ensures["rem"]["parameters"] == {"MACHINE": "devbox", "MEMBER_ID": "rem"}

        # The board fills with no view, from the runner's own poll.
        def queued_ids() -> list[str]:
            snap = member(redis_client, "factories", "fac")
            return [row["order_id"] for row in (snap.state.get("queued") if snap else None) or []]

        assert _wait(lambda: queued in queued_ids())
        assert _wait(lambda: redis_client.hget(remote_wire.cloudtarget_key("rem"), "machine") == "devbox")
        # The back-end is the only listener the runner leaves on WORK:<member_id>.
        assert dict(redis_client.pubsub_numsub(work_wire.work_channel("fac"), work_wire.work_channel("rem"))) == {
            work_wire.work_channel("fac"): 0,
            work_wire.work_channel("rem"): 0,
        }

        reply = ask(redis_client, rp.action_call("factories", "fac", "REMOVE_QUEUED_ORDER", {"order_id": queued}))
        assert reply.ok and reply.result is True, reply
        assert finished(redis_client)[-1]["order_id"] == queued
        assert _wait(lambda: queued not in queued_ids())
    finally:
        runner.scheduler.stop()
        thread.join(timeout=5)
        runner.close()
        supervisor.close()
