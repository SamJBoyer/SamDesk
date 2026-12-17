"""Wave 5 acceptance tests with the real Supervisor, runner and factory processes."""

from pathlib import Path

import pytest

from conftest import ask_runner, wait_for
from samdesk_contracts.node_runtime import pid_is_alive
from samdesk_contracts.runner import protocol as rp
from samdesk_contracts.supervisor_client import RUNNINGNODES_PREFIX
from samdesk_contracts.wire import cloud, work
from test_canvas_viewer import pulse_graph, record


def factory_backend(client) -> dict:
    rows = [client.hgetall(key) for key in client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*")]
    return next((row for row in rows if row.get("node_endpoint") == "CursorCloudFactory"), {})


@pytest.mark.parametrize(
    "runner_stack", [{"CursorCloudFactory": Path(__file__).with_name("runner_test_factory.py")}],
    indirect=True, ids=["real-factory"],
)
def test_unviewed_factory_links_issue_after_reload_while_two_graphs_run(runner_stack) -> None:
    # No canvas or viewer is created in this test.
    client = runner_stack.client
    graph = pulse_graph()
    graph["members"]["factory"] = record("factory", "CursorCloudFactory", 500)
    runner_stack.start("jobs", graph)
    runner_stack.start("clock", pulse_graph())
    assert client.smembers(rp.GRAPHS_KEY) == {"jobs", "clock"}
    initial = {
        name: runner_stack.member(name, "p1").state["pulses"] for name in ("jobs", "clock")
    }
    assert wait_for(lambda: all(
        runner_stack.member(name, "p1").state["pulses"] > pulses for name, pulses in initial.items()
    ))
    assert wait_for(lambda: client.pubsub_numsub(work.work_channel("factory"))[0][1] == 1)
    order = work.dispatch_work(client, "factory", {
        "repo_url": "https://github.com/acme/widgets", "issue": "41",
        "title": "Fix the lamp", "instructions": "Fix the lamp.", "auto_pr": True,
    })
    assert wait_for(lambda: any(
        row["order_id"] == order for row in runner_stack.member("jobs", "factory").state["running"]
    ))
    before = factory_backend(client)
    assert before and pid_is_alive(int(before["PID"]))

    reply = ask_runner(client, rp.lifecycle_reload("jobs"))
    assert reply.ok, reply
    assert factory_backend(client)["unique_id"] == before["unique_id"]
    assert pid_is_alive(int(before["PID"]))
    assert not client.exists(cloud.cloudsettled_key(order))

    client.set("test:cursor:release", "1")
    assert wait_for(lambda: any(
        row["order_id"] == order and row["status"] == cloud.STATUS_FINISHED
        for row in runner_stack.member("jobs", "factory").state["completed"]
    ))
    assert client.hget(cloud.cloudsettled_key(order), "pr_url") == "https://github.com/acme/widgets/pull/1"
    bodies = client.lrange("test:github:pull-bodies", 0, -1)
    assert bodies == ["Fixed the lamp.\n\nCloses #41\n"]


@pytest.mark.canvas
def test_panel_controls_runner_and_backend_together(runner_canvas, runner_stack, monkeypatch) -> None:
    from samdesk_canvas.panels import runners
    from test_runners_panel import click, tag, view

    monkeypatch.setattr(runners, "POLL_S", 0.05)
    document = {"members": {"factory": record("factory", "CursorCloudFactory")}, "connections": []}
    canvas = runner_canvas("jobs", document, start=False, supervisor_panel=True)
    panel = view(canvas)
    client = runner_stack.client
    canvas.wait_until(lambda: panel.read_once and panel.viewed == "jobs", timeout=10)

    def start():
        click(tag("start"))
        canvas.wait_until(
            lambda: panel.last_reply.startswith("started jobs") and panel.snapshot.row("jobs")
            and factory_backend(client),
            timeout=30,
        )
        canvas.wait_attached()
        assert set(canvas.model.members) == {"factory"}
        return factory_backend(client)

    first = start()
    runner_id = client.hget(rp.heartbeat_key("jobs"), "runner_id")
    click(tag("reload"))
    canvas.wait_until(lambda: panel.last_reply == "reloaded jobs", timeout=30)
    assert factory_backend(client)["unique_id"] == first["unique_id"]
    assert pid_is_alive(int(first["PID"]))

    click(tag("stop"))
    canvas.wait_until(lambda: panel.last_reply == "stopped jobs" and not canvas.model.members, timeout=30)
    assert not client.exists(rp.heartbeat_key("jobs"))
    assert not factory_backend(client)
    assert not pid_is_alive(int(first["PID"]))

    second = start()
    assert runner_id and client.hget(rp.heartbeat_key("jobs"), "runner_id") != runner_id
    assert second["unique_id"] != first["unique_id"] and pid_is_alive(int(second["PID"]))
