"""ClaudeCodeFactory node (#557): the model, headless, over the real back-end loop.

No Dear PyGui for the board tests: the model runs on a ``samdesk_runtime.ModelHost``
against the fenced test Redis, as a graph runner hosts it. Where an order has to
move (launch, PR, failure), the real ``ClaudeCodeManager`` runs beside it with its
real runtime over a fake agent-host (``FakeRunner``: the files the runner leaves in
``agent-control``) and the fake GitHub from ``test_claude_code_factory``. No ``claude``
runs, nothing touches the network, the subscription or the owner's Redis.

The canvas view is covered by ``test_claude_code_view`` (``canvas``).
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest
from conftest import TEST_INPUT_ID
from samdesk_contracts import discover_frontends
from samdesk_contracts.runner.io_seam import HostIo
from samdesk_contracts.runner.model import ModelContext, check_model_class
from samdesk_contracts.wire import claude_code as wire
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import work as work_wire
from samdesk_runtime import ModelHost, Scheduler
from test_claude_code_factory import GH, OAUTH, REPO, FakeGithub, FakeRunner, TraceBus

from claude_code_model import (
    ClaudeCodeFactoryModel,
    clamp_agents,
    host_fault,
    pin_fault,
)

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"
NODE = "ClaudeCodeFactory"
FAST = 0.05
LIMIT = {
    "is_error": True, "result": "Claude AI usage limit reached|1800000000", "api_error_status": 429,
    "terminal_reason": "api_error", "subtype": "success",
}


class Stack:
    """The real manager and runtime on the test Redis, over a fake agent-host and a fake GitHub."""

    def __init__(self, redis_client: Any, monkeypatch: pytest.MonkeyPatch, **manager_options: Any) -> None:
        from ClaudeCodeManager.control import AgentControl
        from ClaudeCodeManager.manager import ClaudeCodeManager
        from ClaudeCodeManager.runtime import ClaudeCodeFactory

        monkeypatch.setenv("GH_TOKEN", GH)
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", OAUTH)
        monkeypatch.delenv("SAMDESK_SECRETS_DIR", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        self.redis = redis_client
        self.root = Path(tempfile.mkdtemp(prefix="cc557-"))
        self.control = AgentControl(self.root / "control")
        self.runner = FakeRunner(self.control)
        self.github = FakeGithub()
        runtime = ClaudeCodeFactory(
            control=self.control, max_turns=7, run_timeout_min=5.0, github=self.github,
            trace_client=TraceBus(), cancel_wait=0.4,
        )
        options: dict[str, Any] = dict(
            redis=redis_client, runtime=runtime, input_id=TEST_INPUT_ID, run_poll_interval=0.0,
            retry_delay=0.0, github=self.github, max_agents=1,
        )
        options.update(manager_options)
        self.manager = ClaudeCodeManager(**options)
        self.manager.ensure_listen()

    def close(self) -> None:
        import shutil

        shutil.rmtree(self.root, ignore_errors=True)

    def order(self, **extra: Any) -> str:
        order_id = work_wire.new_order_id()
        contract = {
            "order_id": order_id, "repo_url": REPO, "title": "Fix the thing",
            "instructions": "make the change", "who": "anthropic:claude-sonnet-5-5", "issue": "7",
            "input_id": TEST_INPUT_ID, **extra,
        }
        work_wire.dispatch_work(self.redis, TEST_INPUT_ID, contract)
        return order_id

    def launch(self, **extra: Any) -> str:
        order_id = self.order(**extra)
        assert self.manager.poll_orders() == 1
        return order_id

    def poll(self) -> None:
        self.manager.poll_runs(force=True)

    def finish_with_pr(self, order_id: str) -> str:
        """The runner claims the job, the agent works and opens a PR, the run ends."""
        self.runner.claim(order_id)
        job = self.runner.work(order_id)
        url = self.github.open_pr(job["branch"])
        self.runner.finish(order_id)
        return url

    def settled(self, order_id: str) -> dict[str, str]:
        return self.redis.hgetall(cloud_wire.cloudsettled_key(order_id))


@pytest.fixture
def host(redis_client, monkeypatch):
    import claude_code_model

    monkeypatch.setattr(claude_code_model, "POLL_INTERVAL_SEC", FAST)
    monkeypatch.delenv("SAMDESK_AGENT_CONTROL", raising=False)
    scheduler = Scheduler(name="claude-code-board")
    yield ModelHost("claude-code-board", scheduler, redis_url=os.environ["REDIS_URL"])
    scheduler.close()


@pytest.fixture
def stack(redis_client, monkeypatch):
    built = Stack(redis_client, monkeypatch)
    yield built
    built.close()


def _run(host: ModelHost, predicate, timeout: float = 10.0) -> None:
    assert host.scheduler.run_until(predicate, timeout=timeout)


def _board(host: ModelHost) -> ClaudeCodeFactoryModel:
    member = host.add_member(TEST_INPUT_ID, NODE, ClaudeCodeFactoryModel)
    host.start()
    return member.model  # type: ignore[return-value]


def _completed(host: ModelHost) -> dict[str, dict[str, str]]:
    return {row["order_id"]: row for row in host.call(TEST_INPUT_ID, "LIST_COMPLETED_ORDERS")}


# --- the contract --------------------------------------------------------------------


def test_the_model_fits_the_contract() -> None:
    assert check_model_class(ClaudeCodeFactoryModel) == []
    assert ClaudeCodeFactoryModel.node_name == NODE
    assert issubclass(ClaudeCodeFactoryModel, HostIo)
    assert not ClaudeCodeFactoryModel.address_sink, "WORK:<member_id> is the back-end's"
    assert ClaudeCodeFactoryModel.backends == (NODE,)
    assert ClaudeCodeFactoryModel.wire is wire


def test_the_model_declares_the_same_pins_and_actions_as_the_view() -> None:
    from samdesk_contracts.discovery import node_module

    entry = node_module(NODE)
    spec = entry.get_model_spec()
    assert spec.name == NODE and spec.model is ClaudeCodeFactoryModel
    import claude_code_actions

    assert spec.model.pins == claude_code_actions.PINS
    assert spec.model.actions == claude_code_actions.ACTIONS


@pytest.mark.parametrize(
    "parameters",
    [{}, {"MAX_AGENTS": "3"}, {"MAX_AGENTS": "2", "RUN_TIMEOUT_MIN": "30", "MAX_TURNS": "50", "MAX_DEPTH": "4"}],
)
def test_the_runner_ensures_what_the_canvas_launches(parameters: dict) -> None:
    from samdesk_contracts.discovery import node_module

    entry = node_module(NODE)
    fe = entry.get_fe_spec(parameters)
    be = entry.get_be_spec()

    class Port:
        def changed(self) -> None:
            pass

    model = ClaudeCodeFactoryModel(
        ModelContext(graph="g", member_id="m1", port=Port(), parameters=parameters)  # type: ignore[arg-type]
    )
    assert tuple(fe.backends) == model.backends == (be.name,)
    assert dict(fe.backend_parameters or {}) == {
        key: value for key, value in model.backend_parameters().items() if key in parameters
    }
    assert be.argv[-2:] == ["-m", "ClaudeCodeManager"]


def test_the_canvas_holds_only_the_secret_it_uses() -> None:
    """The back-end looks up the pull request: GH_TOKEN. The OAuth token and the agent's token are agent-host's."""
    from samdesk_contracts.discovery import node_module

    be = node_module(NODE).get_be_spec()
    assert set(be.secrets) == {"GH_TOKEN"}
    for name in ("CLAUDE_CODE_OAUTH_TOKEN", "AGENT_GH_TOKEN", "ANTHROPIC_API_KEY"):
        assert name not in be.secrets


def test_loading_the_model_spec_imports_no_dear_pygui() -> None:
    code = (
        "import sys\n"
        "from samdesk_contracts.discovery import load_model_spec\n"
        f"spec = load_model_spec({NODE!r})\n"
        f"assert spec is not None and spec.name == {NODE!r}\n"
        "leaked = sorted(m for m in sys.modules if m.split('.')[0] in "
        "{'dearpygui', 'samdesk_ui', 'samdesk_canvas', 'claude_code_frontend', "
        "'cloud_factory_frontend'} or m.endswith('_app'))\n"
        "print(','.join(leaked))\n"
    )
    env = {
        "PYTHONPATH": str(SOURCE / "contracts"),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "SAMDESK_LOGS_ROOT": os.environ.get("SAMDESK_LOGS_ROOT", ""),
    }
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


def test_the_runner_catalog_finds_the_model() -> None:
    from samdesk_runtime.runner.catalog import ModelCatalog

    entry = ModelCatalog().lookup(NODE)
    assert entry.model is ClaudeCodeFactoryModel and not entry.failed and entry.problem == ""


def test_the_node_is_in_the_catalog_with_its_pins_and_actions() -> None:
    spec = discover_frontends()[NODE]
    assert spec.summary.endswith(".")
    assert {(p.name, p.kind, p.role) for p in spec.pins} == {("task", "task", "in"), ("model", "model", "in")}
    assert {a.name for a in spec.actions} == {
        "LIST_QUEUED_ORDERS",
        "LIST_RUNNING_CLOUD_AGENTS",
        "ABORT_CLOUD_AGENT",
        "REMOVE_QUEUED_ORDER",
        "LIST_COMPLETED_ORDERS",
        "DISMISS_COMPLETED_ORDER",
    }
    flags = {a.name: (a.external, a.destructive) for a in spec.actions}
    assert flags["ABORT_CLOUD_AGENT"] == (True, True)
    assert flags["REMOVE_QUEUED_ORDER"] == (True, True)
    assert flags["DISMISS_COMPLETED_ORDER"] == (False, True)
    assert not flags["LIST_COMPLETED_ORDERS"][0]
    assert {"MAX_AGENTS", "RUN_TIMEOUT_MIN", "MAX_TURNS", "MAX_DEPTH"} == set(spec.parameters)


def test_the_node_has_a_hue_of_its_own() -> None:
    from samdesk_contracts.chrome import costume_for

    mine = costume_for(NODE)
    assert mine.title.strip() == "CLAUDE CODE FACTORY"
    for other in (
        "CursorCloudFactory", "CursorRemoteFactory", "IssueSelector", "GhAccessNode", "Pulse", "Model",
        "Folder", "VisionBoard", "StickyNote", "WorkOrderStage",
    ):
        assert mine.title_color != costume_for(other).title_color, other
        assert mine.hover_color != costume_for(other).hover_color, other


# --- the MODEL pin ---------------------------------------------------------------------


@pytest.mark.parametrize("value", ["", "anthropic:claude-sonnet-5-5", "anthropic:claude-opus-5-5"])
def test_an_anthropic_model_or_none_is_accepted(value: str) -> None:
    assert pin_fault(value) == ""


@pytest.mark.parametrize("value", ["grok-4.7", "composer-2.5 fast=true", "cursor:grok-4.7"])
def test_another_providers_model_is_refused_with_a_clear_fault(value: str) -> None:
    fault = pin_fault(value)
    assert "cursor" in fault and "anthropic" in fault and "provider" in fault


def test_the_pin_fault_reaches_the_board_and_clears_with_the_cable(host: ModelHost, redis_client) -> None:
    model = _board(host)
    _run(host, lambda: model.polls >= 1)
    assert host.snapshot(TEST_INPUT_ID)["state"]["pin_fault"] == ""
    assert model.has_error is False

    model.on_value("model", "grok-4.7")
    _run(host, lambda: model.polls >= 3)
    state = host.snapshot(TEST_INPUT_ID)["state"]
    assert state["model"] == "grok-4.7" and "provider" in state["pin_fault"]
    assert state["has_error"] is True and state["fault"] == state["pin_fault"], "every poll keeps saying so"

    model.on_value("model", "anthropic:claude-sonnet-5-5")
    polls = model.polls
    _run(host, lambda: model.polls >= polls + 2)
    state = host.snapshot(TEST_INPUT_ID)["state"]
    assert state["pin_fault"] == "" and state["has_error"] is False and state["fault"] == ""

    model.on_value("model", "composer-2.5")
    model.on_value("model", None)  # the cable was cut
    assert model.pin_fault_text == ""


def test_a_restored_cursor_model_is_still_refused() -> None:
    class Port:
        def changed(self) -> None:
            pass

    model = ClaudeCodeFactoryModel(ModelContext(graph="g", member_id="m", port=Port()))  # type: ignore[arg-type]
    model.restore({"model": "grok-4.7", "reasons": {"o1": "usage limit"}})
    assert model.pin_fault_text and model.reasons == {"o1": "usage limit"}
    model.restore({})  # an older snapshot
    assert model.pin_fault_text == "" and model.reasons == {}


# --- the parameters ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "agents"),
    [(1, 1), ("2", 2), (4, 4), (9, 4), (0, 1), (-3, 1), ("abc", 1), (None, 1), ("2.7", 2), (float("inf"), 1)],
)
def test_the_agent_count_is_one_to_the_slot_count(value: Any, agents: int) -> None:
    assert clamp_agents(value) == agents


def test_set_max_agents_keeps_a_good_value_and_clamps_the_rest(host: ModelHost) -> None:
    model = _board(host)
    assert host.snapshot(TEST_INPUT_ID)["state"]["max_agents"] == 1, "one by default"
    assert host.call(TEST_INPUT_ID, "set_max_agents", {"agents": 3}) == 3
    assert model.backend_parameters()["MAX_AGENTS"] == "3"
    assert host.snapshot(TEST_INPUT_ID)["state"]["settings"]["MAX_AGENTS"] == "3"
    assert host.call(TEST_INPUT_ID, "set_max_agents", {"agents": 99}) == 4, "at most agent-host's four slots"
    assert host.call(TEST_INPUT_ID, "set_max_agents", {"agents": 0}) == 1


def test_every_launch_parameter_reaches_the_state_the_view_saves(host: ModelHost) -> None:
    model = host.add_member(
        TEST_INPUT_ID, NODE, ClaudeCodeFactoryModel,
        parameters={"MAX_AGENTS": "2", "RUN_TIMEOUT_MIN": "30", "MAX_TURNS": "50"},
    ).model
    host.start()
    settings = host.snapshot(TEST_INPUT_ID)["state"]["settings"]
    assert settings == {"MAX_AGENTS": "2", "RUN_TIMEOUT_MIN": "30", "MAX_TURNS": "50"}
    assert model.backend_parameters() == {"MAX_AGENTS": "2", "RUN_TIMEOUT_MIN": "30", "MAX_TURNS": "50"}


# --- the agent-host check ------------------------------------------------------------------


def test_host_fault_says_why_agent_host_cannot_take_a_job(tmp_path: Path) -> None:
    import json
    import time

    assert host_fault(tmp_path / "no-such-volume") == "", "no volume: nothing is asserted"
    assert "no heartbeat" in host_fault(tmp_path)
    beat = tmp_path / "heartbeat"
    beat.write_text(json.dumps({"ts": time.time(), "egress": "filtered"}))
    assert host_fault(tmp_path) == ""
    beat.write_text(json.dumps({"ts": time.time() - 120, "egress": "filtered"}))
    assert "not running" in host_fault(tmp_path) and "120s" in host_fault(tmp_path)
    beat.write_text(json.dumps({"ts": time.time(), "egress": "off"}))
    assert "no egress filter" in host_fault(tmp_path)
    beat.write_text("{not json")
    assert "not running" in host_fault(tmp_path)


def test_a_dead_or_unfiltered_agent_host_lights_the_lamp_before_an_order_fails(
    host: ModelHost, stack: Stack, monkeypatch
) -> None:
    monkeypatch.setenv("SAMDESK_AGENT_CONTROL", str(stack.control.root))
    model = _board(host)
    _run(host, lambda: model.polls >= 2)
    assert model.has_error is False and host.snapshot(TEST_INPUT_ID)["state"]["host_fault"] == ""

    stack.runner.beat(age=120)
    polls = model.polls
    _run(host, lambda: model.polls >= polls + 2)
    state = host.snapshot(TEST_INPUT_ID)["state"]
    assert "agent-host is not running" in state["host_fault"] and state["has_error"] is True
    assert state["fault"] == state["host_fault"]

    (stack.control.root / "heartbeat").write_text(f'{{"ts": {__import__("time").time()}, "egress": "none"}}')
    polls = model.polls
    _run(host, lambda: model.polls >= polls + 2)
    assert "no egress filter" in host.snapshot(TEST_INPUT_ID)["state"]["host_fault"]

    stack.runner.beat()
    polls = model.polls
    _run(host, lambda: model.polls >= polls + 2)
    state = host.snapshot(TEST_INPUT_ID)["state"]
    assert state["host_fault"] == "" and state["has_error"] is False and state["fault"] == ""


# --- the board ---------------------------------------------------------------------------


def test_the_board_follows_claudecoderun_and_only_that(host: ModelHost, redis_client) -> None:
    from test_factory_models import seed_cloud_run, store_order

    mine = store_order(redis_client, TEST_INPUT_ID, title="claude ticket")
    redis_client.hset(
        wire.claudecoderun_key(wire.run_key_for_order(mine)),
        mapping=wire.claudecoderun_fields(
            order_id=mine, repo_url=REPO, title="claude ticket", status=wire.STATUS_RUNNING,
            run_id="sess-1", input_id=TEST_INPUT_ID,
        ),
    )
    cursor = store_order(redis_client, TEST_INPUT_ID, title="cursor ticket")
    seed_cloud_run(redis_client, cursor)  # a CLOUDRUN: the Cursor board's

    model = _board(host)
    _run(host, lambda: model.polls >= 1)

    running = host.call(TEST_INPUT_ID, "LIST_RUNNING_CLOUD_AGENTS")
    assert [(row["agent_id"], row["order_id"]) for row in running] == [(f"cc-{mine}", mine)]
    assert {row["order_id"] for row in host.call(TEST_INPUT_ID, "LIST_QUEUED_ORDERS")} == {cursor}


def test_the_cursor_board_does_not_follow_a_claude_code_run(host: ModelHost, redis_client) -> None:
    from cloud_factory_model import CursorCloudFactoryModel
    from test_factory_models import store_order

    order = store_order(redis_client, "fac", title="claude ticket")
    redis_client.hset(
        wire.claudecoderun_key(wire.run_key_for_order(order)),
        mapping=wire.claudecoderun_fields(order_id=order, repo_url=REPO, title="t", status=wire.STATUS_RUNNING),
    )
    model = host.add_member("fac", "CursorCloudFactory", CursorCloudFactoryModel).model
    host.start()
    _run(host, lambda: model.polls >= 1)
    assert host.call("fac", "LIST_RUNNING_CLOUD_AGENTS") == []


def test_an_order_goes_in_a_pr_comes_out_and_the_board_settles(host: ModelHost, stack: Stack, redis_client) -> None:
    model = _board(host)
    order_id = stack.order()
    assert stack.manager.poll_orders() == 1
    _run(host, lambda: [r["order_id"] for r in host.call(TEST_INPUT_ID, "LIST_RUNNING_CLOUD_AGENTS")] == [order_id])
    assert host.call(TEST_INPUT_ID, "LIST_QUEUED_ORDERS") == []
    assert redis_client.exists(f"CLAUDECODERUN:cc-{order_id}") and not list(redis_client.scan_iter(match="CLOUDRUN:*"))

    url = stack.finish_with_pr(order_id)
    stack.poll()

    _run(host, lambda: order_id in _completed(host) and not host.call(TEST_INPUT_ID, "LIST_RUNNING_CLOUD_AGENTS"))
    row = _completed(host)[order_id]
    assert row["status"] == "finished" and row["pr_url"] == url and row["issue"] == "7" and row["reason"] == ""
    assert host.call(TEST_INPUT_ID, "LIST_QUEUED_ORDERS") == []
    assert model.has_error is False

    # Dismiss takes it off this board only; the settlement stays.
    assert host.call(TEST_INPUT_ID, "DISMISS_COMPLETED_ORDER", {"order_id": order_id}) is True
    assert _completed(host) == {}
    assert stack.settled(order_id)["status"] == "finished"


def test_a_second_order_waits_in_the_queue_for_a_free_slot(host: ModelHost, stack: Stack) -> None:
    _board(host)
    first = stack.order(title="first")
    second = stack.order(title="second")
    stack.manager.poll_orders()
    _run(host, lambda: [r["order_id"] for r in host.call(TEST_INPUT_ID, "LIST_RUNNING_CLOUD_AGENTS")] == [first])
    assert [r["order_id"] for r in host.call(TEST_INPUT_ID, "LIST_QUEUED_ORDERS")] == [second], "MAX_AGENTS is 1"

    stack.finish_with_pr(first)
    stack.poll()
    stack.manager.poll_orders()
    _run(host, lambda: [r["order_id"] for r in host.call(TEST_INPUT_ID, "LIST_RUNNING_CLOUD_AGENTS")] == [second])
    assert host.call(TEST_INPUT_ID, "LIST_QUEUED_ORDERS") == []


def test_a_held_order_is_queued_not_undelivered(host: ModelHost, stack: Stack, redis_client, monkeypatch) -> None:
    """The board reads ``CLAUDECODEQUEUE``: an order held there is waiting, however old."""
    import samdesk_contracts.runner.factory as factory

    monkeypatch.setattr(factory, "STALE_AFTER_SEC", 0.0)
    _board(host)
    first = stack.order(title="first")
    second = stack.order(title="second")
    stack.manager.poll_orders()
    assert redis_client.lrange(wire.cloudqueue_key(TEST_INPUT_ID), 0, -1) == [second]
    _run(host, lambda: [r["order_id"] for r in host.call(TEST_INPUT_ID, "LIST_QUEUED_ORDERS")] == [second])
    queued = host.call(TEST_INPUT_ID, "LIST_QUEUED_ORDERS")[0]
    assert queued["status"] == "", "not marked undelivered"
    assert first


def test_a_usage_limit_is_a_failed_row_that_says_so(host: ModelHost, stack: Stack, redis_client) -> None:
    model = _board(host)
    order_id = stack.launch()
    stack.runner.claim(order_id)
    stack.runner.finish(order_id, result=LIMIT, exit_code=1)
    stack.poll()

    _run(host, lambda: order_id in _completed(host))
    row = _completed(host)[order_id]
    assert row["status"] == "error" and row["pr_url"] == ""
    assert row["reason"].startswith("Claude usage limit:")
    assert model.reasons[order_id] == row["reason"]
    assert host.snapshot(TEST_INPUT_ID)["state"]["reasons"][order_id] == row["reason"]
    assert model.has_error is True, "the node lamp says something failed"


def test_a_missing_agent_gh_token_is_a_failed_row_that_names_it(host: ModelHost, stack: Stack) -> None:
    _board(host)
    order_id = stack.launch()
    detail = "AGENT_GH_TOKEN is not set in agent-host: the agent needs a fine-grained token of its own"
    stack.runner.state(order_id, status="startup_error", detail=detail)
    stack.poll()

    _run(host, lambda: order_id in _completed(host))
    row = _completed(host)[order_id]
    assert row["status"] == "startup_error" and "AGENT_GH_TOKEN" in row["reason"]


def test_agent_host_down_is_a_failed_row_after_the_retries(host: ModelHost, stack: Stack) -> None:
    _board(host)
    stack.runner.beat(age=300)
    order_id = stack.order()
    for _ in range(6):
        stack.manager.poll_orders()
    _run(host, lambda: order_id in _completed(host))
    row = _completed(host)[order_id]
    assert row["status"] == "startup_error" and "agent-host is not running" in row["reason"]
    assert not list((stack.control.root / "jobs").iterdir()), "no job was written"


def test_a_failed_row_without_a_reason_has_an_empty_one(host: ModelHost, redis_client) -> None:
    from test_factory_models import store_order

    order_id = store_order(redis_client, TEST_INPUT_ID, title="gone")
    redis_client.hset(
        cloud_wire.cloudsettled_key(order_id),
        mapping=wire.cloudfinished_fields(order_id=order_id, status=wire.STATUS_ERROR, agent_id=f"cc-{order_id}"),
    )
    _board(host)
    _run(host, lambda: order_id in _completed(host))
    assert _completed(host)[order_id]["reason"] == ""


def test_an_aborted_run_is_failed_and_the_runner_is_told_to_stop(host: ModelHost, stack: Stack, redis_client) -> None:
    _board(host)
    order_id = stack.launch()
    stack.runner.claim(order_id)
    stack.poll()
    _run(host, lambda: host.call(TEST_INPUT_ID, "LIST_RUNNING_CLOUD_AGENTS"))
    agent_id = f"cc-{order_id}"

    assert host.call(TEST_INPUT_ID, "ABORT_CLOUD_AGENT", {"agent_id": "nope"}) is False
    assert host.call(TEST_INPUT_ID, "ABORT_CLOUD_AGENT", {"agent_id": agent_id}) is True
    report = [fields for _id, fields in redis_client.xrange(cloud_wire.CLOUDFINISHED_STREAM)][-1]
    assert report["order_id"] == order_id and report["status"] == "error" and report["agent_id"] == agent_id

    import threading

    def confirm() -> None:  # the runner kills the slot and confirms
        import time

        path = stack.control.cancel_path(order_id)
        for _ in range(100):
            if path.exists():
                stack.runner.state(order_id, status="cancelled", killed="cancel", finished_at=time.time())
                return
            time.sleep(0.02)

    worker = threading.Thread(target=confirm)
    worker.start()
    stack.poll()
    worker.join()
    assert stack.control.cancel_path(order_id).exists(), "agent-host got the cancel"
    _run(host, lambda: _completed(host).get(order_id, {}).get("status") == "error")


def test_remove_refuses_a_queued_order_as_cancelled(host: ModelHost, redis_client) -> None:
    from test_factory_models import store_order

    queued = store_order(redis_client, TEST_INPUT_ID, title="queued ticket")
    model = _board(host)
    _run(host, lambda: model.orders)

    assert host.call(TEST_INPUT_ID, "REMOVE_QUEUED_ORDER", {"order_id": "nope"}) is False
    assert host.call(TEST_INPUT_ID, "REMOVE_QUEUED_ORDER", {"order_id": queued}) is True
    report = [fields for _id, fields in redis_client.xrange(cloud_wire.CLOUDFINISHED_STREAM)][-1]
    assert report["order_id"] == queued and report["status"] == "cancelled" and report["agent_id"] == ""
    _run(host, lambda: _completed(host).get(queued, {}).get("status") == "cancelled")


def test_state_survives_a_restore() -> None:
    class Port:
        def changed(self) -> None:
            pass

    model = ClaudeCodeFactoryModel(ModelContext(graph="g", member_id="m", port=Port()))  # type: ignore[arg-type]
    state: dict[str, Any] = model.state()
    again = ClaudeCodeFactoryModel(ModelContext(graph="g", member_id="m", port=Port()))  # type: ignore[arg-type]
    again.restore(state)
    assert again.state() == state
