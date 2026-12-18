"""ClaudeCloudFactory node (#558): the model, headless, over the real back-end loop.

No Dear PyGui for the board tests: the model runs on a ``samdesk_runtime.ModelHost``
against the fenced test Redis, as a graph runner hosts it. Where an order has to
move (launch, PR, budget), the real ``ClaudeCloudManager`` loop runs beside it
over the fake Managed Agents client and the fake GitHub from
``test_claude_cloud_flow``; nothing touches the network or Anthropic.

The canvas view is covered by ``test_claude_cloud_view`` (``canvas``).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import TEST_INPUT_ID
from samdesk_contracts import discover_frontends
from samdesk_contracts.runner.io_seam import HostIo
from samdesk_contracts.runner.model import ModelContext, check_model_class
from samdesk_contracts.wire import claude_cloud as wire
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_runtime import ModelHost, Scheduler
from test_claude_cloud_flow import CONFIG, Stack, branch_of

from claude_cloud_model import ClaudeCloudFactoryModel, clean_budget, pin_fault

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"
NODE = "ClaudeCloudFactory"
FAST = 0.05


@pytest.fixture
def host(redis_client, monkeypatch):
    import claude_cloud_model

    monkeypatch.setattr(claude_cloud_model, "POLL_INTERVAL_SEC", FAST)
    scheduler = Scheduler(name="claude-board")
    yield ModelHost("claude-board", scheduler, redis_url=os.environ["REDIS_URL"])
    scheduler.close()


@pytest.fixture
def stack(redis_client) -> Stack:
    redis_client.hset(wire.CLAUDECLOUD_CONFIG_KEY, mapping=CONFIG)
    return Stack(redis_client)


def _run(host: ModelHost, predicate, timeout: float = 10.0) -> None:
    assert host.scheduler.run_until(predicate, timeout=timeout)


def _board(host: ModelHost) -> ClaudeCloudFactoryModel:
    member = host.add_member(TEST_INPUT_ID, NODE, ClaudeCloudFactoryModel)
    host.start()
    return member.model  # type: ignore[return-value]


def _completed(host: ModelHost) -> dict[str, dict[str, str]]:
    return {row["order_id"]: row for row in host.call(TEST_INPUT_ID, "LIST_COMPLETED_ORDERS")}


# --- the contract --------------------------------------------------------------------


def test_the_model_fits_the_contract() -> None:
    assert check_model_class(ClaudeCloudFactoryModel) == []
    assert ClaudeCloudFactoryModel.node_name == NODE
    assert issubclass(ClaudeCloudFactoryModel, HostIo)
    assert not ClaudeCloudFactoryModel.address_sink, "WORK:<member_id> is the back-end's"
    assert ClaudeCloudFactoryModel.backends == (NODE,)
    assert ClaudeCloudFactoryModel.wire is wire


def test_the_model_declares_the_same_pins_and_actions_as_the_view() -> None:
    from samdesk_contracts.discovery import node_module

    entry = node_module(NODE)
    spec = entry.get_model_spec()
    assert spec.name == NODE and spec.model is ClaudeCloudFactoryModel
    import claude_cloud_actions

    assert spec.model.pins == claude_cloud_actions.PINS
    assert spec.model.actions == claude_cloud_actions.ACTIONS


@pytest.mark.parametrize("parameters", [{}, {"BUDGET_USD": "2.5"}, {"BUDGET_USD": "2.5", "MAX_DEPTH": "4"}])
def test_the_runner_ensures_what_the_canvas_launches(parameters: dict) -> None:
    from samdesk_contracts.discovery import node_module

    entry = node_module(NODE)
    fe = entry.get_fe_spec(parameters)
    be = entry.get_be_spec()

    class Port:
        def changed(self) -> None:
            pass

    model = ClaudeCloudFactoryModel(
        ModelContext(graph="g", member_id="m1", port=Port(), parameters=parameters)  # type: ignore[arg-type]
    )
    assert tuple(fe.backends) == model.backends == (be.name,)
    assert dict(fe.backend_parameters or {}) == {
        key: value for key, value in model.backend_parameters().items() if key in parameters
    }
    assert be.argv[-2:] == ["-m", "ClaudeCloudManager"]
    assert {"ANTHROPIC_API_KEY", "GH_TOKEN"} == set(be.secrets)


def test_loading_the_model_spec_imports_no_dear_pygui() -> None:
    code = (
        "import sys\n"
        "from samdesk_contracts.discovery import load_model_spec\n"
        f"spec = load_model_spec({NODE!r})\n"
        f"assert spec is not None and spec.name == {NODE!r}\n"
        "leaked = sorted(m for m in sys.modules if m.split('.')[0] in "
        "{'dearpygui', 'samdesk_ui', 'samdesk_canvas', 'claude_cloud_frontend', "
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
    assert entry.model is ClaudeCloudFactoryModel and not entry.failed and entry.problem == ""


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
    assert {"BUDGET_USD", "MAX_DEPTH"} == set(spec.parameters)


def test_the_node_has_a_hue_of_its_own() -> None:
    from samdesk_contracts.chrome import costume_for

    mine = costume_for(NODE)
    assert mine.title.strip() == "CLAUDE CLOUD FACTORY"
    for other in ("CursorCloudFactory", "CursorRemoteFactory", "IssueSelector", "GhAccessNode", "Pulse", "Model"):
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

    model = ClaudeCloudFactoryModel(ModelContext(graph="g", member_id="m", port=Port()))  # type: ignore[arg-type]
    model.restore({"model": "grok-4.7", "reasons": {"o1": "budget reached"}, "budget": "5"})
    assert model.pin_fault_text and model.reasons == {"o1": "budget reached"}
    model.restore({})  # an older snapshot
    assert model.pin_fault_text == "" and model.reasons == {}


# --- the budget ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "clean"),
    [("", ""), ("  ", ""), ("5", "5"), ("2.50", "2.50"), ("$10", "10"), ("0", None), ("-3", None), ("abc", None), ("nan", None)],
)
def test_the_budget_is_empty_or_a_positive_number(text: str, clean: str | None) -> None:
    assert clean_budget(text) == clean


def test_set_budget_keeps_a_good_value_and_ignores_a_bad_one(host: ModelHost) -> None:
    model = _board(host)
    assert host.call(TEST_INPUT_ID, "set_budget", {"budget": "2.5"}) == "2.5"
    assert model.backend_parameters() == {"BUDGET_USD": "2.5"}
    assert host.call(TEST_INPUT_ID, "set_budget", {"budget": "lots"}) == "2.5"
    assert host.call(TEST_INPUT_ID, "set_budget", {"budget": ""}) == ""
    assert host.snapshot(TEST_INPUT_ID)["state"]["budget"] == ""


# --- the board ---------------------------------------------------------------------------


def test_the_board_follows_claudecloudrun_and_only_that(host: ModelHost, redis_client) -> None:
    from samdesk_contracts.wire import work as work_wire
    from test_factory_models import seed_cloud_run, store_order

    mine = store_order(redis_client, TEST_INPUT_ID, title="claude ticket")
    redis_client.hset(
        wire.claudecloudrun_key("sesn_9"),
        mapping=wire.claudecloudrun_fields(
            order_id=mine,
            repo_url="https://github.com/acme/widgets",
            title="claude ticket",
            status=wire.STATUS_RUNNING,
            run_id="sesn_9",
        ),
    )
    cursor = store_order(redis_client, TEST_INPUT_ID, title="cursor ticket")
    seed_cloud_run(redis_client, cursor)  # a CLOUDRUN: the Cursor board's

    model = _board(host)
    _run(host, lambda: model.polls >= 1)

    running = host.call(TEST_INPUT_ID, "LIST_RUNNING_CLOUD_AGENTS")
    assert [(row["agent_id"], row["order_id"]) for row in running] == [("sesn_9", mine)]
    assert {row["order_id"] for row in host.call(TEST_INPUT_ID, "LIST_QUEUED_ORDERS")} == {cursor}
    assert work_wire.work_key(mine)  # the WORK hash is what the board reads titles from


def test_the_cursor_board_does_not_follow_a_claude_session(host: ModelHost, redis_client) -> None:
    from cloud_factory_model import CursorCloudFactoryModel
    from test_factory_models import store_order

    order = store_order(redis_client, "fac", title="claude ticket")
    redis_client.hset(
        wire.claudecloudrun_key("sesn_9"),
        mapping=wire.claudecloudrun_fields(
            order_id=order, repo_url="https://github.com/acme/widgets", title="t", status=wire.STATUS_RUNNING
        ),
    )
    model = host.add_member("fac", "CursorCloudFactory", CursorCloudFactoryModel).model
    host.start()
    _run(host, lambda: model.polls >= 1)
    assert host.call("fac", "LIST_RUNNING_CLOUD_AGENTS") == []


def test_an_order_goes_in_and_a_pr_comes_out_and_the_board_settles(
    host: ModelHost, stack: Stack, redis_client
) -> None:
    model = _board(host)
    order_id = stack.order(issue="42")
    assert stack.manager.poll_orders() == 1
    _run(host, lambda: [r["order_id"] for r in host.call(TEST_INPUT_ID, "LIST_RUNNING_CLOUD_AGENTS")] == [order_id])
    assert host.call(TEST_INPUT_ID, "LIST_QUEUED_ORDERS") == []
    assert redis_client.exists("CLAUDECLOUDRUN:sesn_001") and not list(redis_client.scan_iter(match="CLOUDRUN:*"))

    url = stack.github.add_pull("acme", "widgets", branch_of(stack), 5)
    stack.client.go_idle("sesn_001", "end_turn")
    assert stack.manager.poll_runs(force=True) == 1

    _run(host, lambda: order_id in _completed(host) and not host.call(TEST_INPUT_ID, "LIST_RUNNING_CLOUD_AGENTS"))
    row = _completed(host)[order_id]
    assert row["status"] == "finished" and row["pr_url"] == url and row["issue"] == "42" and row["reason"] == ""
    assert host.call(TEST_INPUT_ID, "LIST_QUEUED_ORDERS") == []
    assert model.has_error is False

    # Dismiss takes it off this board only; the settlement stays.
    assert host.call(TEST_INPUT_ID, "DISMISS_COMPLETED_ORDER", {"order_id": order_id}) is True
    assert _completed(host) == {}
    assert redis_client.hgetall(cloud_wire.cloudsettled_key(order_id))["status"] == "finished"


def test_a_budget_reached_session_shows_as_failed_with_that_reason(
    host: ModelHost, stack: Stack, redis_client
) -> None:
    model = _board(host)
    order_id = stack.order()
    stack.manager.poll_orders()
    stack.client.go_idle("sesn_001", "budget_reached")
    assert stack.manager.poll_runs(force=True) == 1
    assert stack.sends() == 0

    _run(host, lambda: order_id in _completed(host))
    row = _completed(host)[order_id]
    assert row["status"] == "error", "failed"
    assert row["reason"] == "budget reached"
    assert row["pr_url"] == ""
    assert model.reasons == {order_id: "budget reached"}
    assert host.snapshot(TEST_INPUT_ID)["state"]["reasons"] == {order_id: "budget reached"}
    assert model.has_error is True, "the node lamp says something failed"
    assert 0 < redis_client.ttl(wire.claudecloud_reason_key(order_id)) <= wire.REASON_TTL_SEC


def test_a_failing_reason_sink_never_changes_the_outcome(stack: Stack, redis_client) -> None:
    def boom(_session_id: str, _reason: str) -> None:
        raise RuntimeError("redis hiccup")

    stack.manager.runtime._on_run_error = boom
    order_id = stack.order()
    stack.manager.poll_orders()
    stack.client.go_idle("sesn_001", "budget_reached")
    assert stack.manager.poll_runs(force=True) == 1
    assert stack.settled(order_id)["status"] == "error"
    assert not redis_client.exists(wire.claudecloud_reason_key(order_id))


def test_a_finished_order_leaves_no_reason(stack: Stack, redis_client) -> None:
    order_id = stack.order()
    stack.manager.poll_orders()
    stack.github.add_pull("acme", "widgets", branch_of(stack), 5)
    stack.client.go_idle("sesn_001", "end_turn")
    stack.manager.poll_runs(force=True)
    assert not redis_client.exists(wire.claudecloud_reason_key(order_id))


def test_an_aborted_session_is_failed_without_a_reason(host: ModelHost, stack: Stack, redis_client) -> None:
    _board(host)
    order_id = stack.order()
    stack.manager.poll_orders()
    _run(host, lambda: host.call(TEST_INPUT_ID, "LIST_RUNNING_CLOUD_AGENTS"))

    assert host.call(TEST_INPUT_ID, "ABORT_CLOUD_AGENT", {"agent_id": "nope"}) is False
    assert host.call(TEST_INPUT_ID, "ABORT_CLOUD_AGENT", {"agent_id": "sesn_001"}) is True
    report = [fields for _id, fields in redis_client.xrange(cloud_wire.CLOUDFINISHED_STREAM)][-1]
    assert report["order_id"] == order_id and report["status"] == "error" and report["agent_id"] == "sesn_001"

    stack.manager.poll_runs(force=True)  # the back-end acts on the report and interrupts the session
    assert stack.client.interrupts == ["sesn_001"]
    _run(host, lambda: _completed(host).get(order_id, {}).get("status") == "error")
    assert _completed(host)[order_id]["reason"] == ""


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

    model = ClaudeCloudFactoryModel(ModelContext(graph="g", member_id="m", port=Port()))  # type: ignore[arg-type]
    state: dict[str, Any] = model.state()
    again = ClaudeCloudFactoryModel(ModelContext(graph="g", member_id="m", port=Port()))  # type: ignore[arg-type]
    again.restore(state)
    assert again.state() == state
