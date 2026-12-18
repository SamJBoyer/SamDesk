"""ClaudeCloudFactory on the canvas (#558): its widgets and the flow, over the fake client.

The canvas is a viewer; the node's model runs in the harness's in-process graph
runner. The Managed Agents client and GitHub are the fakes from
``claude_cloud_fakes``, driven through the real ``ClaudeCloudManager`` loop
(``test_claude_cloud_flow.Stack``). An order goes in, a PR comes out, and the
board settles. No network, no Anthropic call.
"""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from conftest import attach_model
from samdesk_contracts.wire import claude_cloud as wire
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import work as work_wire
from samdesk_ui.cables import pin_tag
from test_claude_cloud_flow import CONFIG, REPO_URL, Stack, branch_of
from test_cloudfactory_flow import _rgb, shows_ticket, ticket_labels

pytestmark = pytest.mark.canvas

TITLE = "Document the frame pump reset"


@pytest.fixture
def stack(redis_client) -> Stack:
    redis_client.hset(wire.CLAUDECLOUD_CONFIG_KEY, mapping=CONFIG)
    return Stack(redis_client)


def place(stack: Stack, member_id: str, **extra) -> str:
    """Post an order to the dropped node and let the real manager launch it."""
    stack.manager.set_input_id(member_id)
    stack.manager.ensure_listen()
    order_id = work_wire.new_order_id()
    contract = {
        "order_id": order_id,
        "repo_url": REPO_URL,
        "title": TITLE,
        "instructions": "Explain in the README why the frame pump needs a reset.",
        "who": "anthropic:claude-sonnet-5-5",
        "input_id": member_id,
        **extra,
    }
    work_wire.dispatch_work(stack.redis, member_id, contract)
    return order_id


def test_the_node_draws_its_board_pins_and_fields(harness) -> None:
    fe = harness.drop("ClaudeCloudFactory")

    for suffix in ("queue_list", "live_list", "complete_list", "reject_btn", "abort_btn", "dismiss_btn", "max_depth", "budget"):
        assert fe.exists(suffix), suffix
    assert fe.exists("task.in") and fe.exists("model.in")
    assert fe.exists("error_lamp")
    assert not fe.exists("send_btn") and not fe.exists("remote_combo")
    from samdesk_contracts.chrome import costume_for

    assert costume_for("ClaudeCloudFactory").title.strip() == "CLAUDE CLOUD FACTORY"


def test_an_order_goes_in_a_pr_comes_out_and_the_board_settles(harness, stack: Stack, redis_client) -> None:
    fe = harness.drop("ClaudeCloudFactory")
    order_id = place(stack, fe.member_id)

    harness.wait_until(lambda: shows_ticket(fe, "queue", TITLE), message="the order on the queued well")
    assert stack.manager.poll_orders() == 1
    harness.wait_until(
        lambda: shows_ticket(fe, "live", TITLE) and not ticket_labels(fe, "queue"),
        message="the launched session on the running well",
    )
    assert redis_client.exists("CLAUDECLOUDRUN:sesn_001")

    url = stack.github.add_pull("acme", "widgets", branch_of(stack), 5)
    stack.client.go_idle("sesn_001", "end_turn")
    assert stack.manager.poll_runs(force=True) == 1

    harness.wait_until(
        lambda: shows_ticket(fe, "complete", TITLE) and not ticket_labels(fe, "live"),
        message="the finished order on the complete well",
    )
    assert ticket_labels(fe, "queue") == []
    rows = {row["order_id"]: row for row in harness.act(fe, "LIST_COMPLETED_ORDERS")}
    assert rows[order_id]["status"] == "finished" and rows[order_id]["pr_url"] == url

    fe.click("dismiss_btn")
    harness.wait_until(lambda: not ticket_labels(fe, "complete"), message="dismiss to clear the row")
    assert redis_client.hgetall(cloud_wire.cloudsettled_key(order_id))["status"] == "finished"


def test_budget_reached_is_a_failed_row_that_says_why(harness, stack: Stack) -> None:
    fe = harness.drop("ClaudeCloudFactory")
    order_id = place(stack, fe.member_id)
    stack.manager.poll_orders()
    stack.client.go_idle("sesn_001", "budget_reached")
    assert stack.manager.poll_runs(force=True) == 1

    harness.wait_until(lambda: shows_ticket(fe, "complete", TITLE), message="the failed order on the complete well")
    from samdesk_contracts.chrome import STATUS_FAIL

    harness.wait_until(
        lambda: fe.user_data(f"complete_lamp_{order_id}") == wire.STATUS_ERROR,
        message="the failed order's lamp state",
    )
    fill = _rgb(dpg.get_item_configuration(fe.tag(f"complete_lamp_{order_id}")).get("fill"))
    assert fill == STATUS_FAIL[:3], "a red lamp"
    harness.wait_until(
        lambda: "budget reached" in str(fe.get(f"complete_title_{order_id}::tip_text") or ""),
        message="the reason on the row's tooltip",
    )
    row = {r["order_id"]: r for r in harness.act(fe, "LIST_COMPLETED_ORDERS")}[order_id]
    assert row["status"] == "error" and row["reason"] == "budget reached"


def test_abort_button_fails_the_running_order(harness, stack: Stack, redis_client) -> None:
    fe = harness.drop("ClaudeCloudFactory")
    order_id = place(stack, fe.member_id)
    stack.manager.poll_orders()
    harness.wait_until(lambda: shows_ticket(fe, "live", TITLE), message="the running session")

    fe.click("abort_btn")
    harness.wait_until(
        lambda: any(
            f["order_id"] == order_id and f["status"] == "error"
            for _i, f in redis_client.xrange(cloud_wire.CLOUDFINISHED_STREAM)
        ),
        message="CLOUDFINISHED error for the aborted session",
    )
    stack.manager.poll_runs(force=True)
    assert stack.client.interrupts == ["sesn_001"]
    harness.wait_until(lambda: shows_ticket(fe, "complete", TITLE), message="the aborted order as failed")


def test_a_cursor_model_on_the_pin_turns_the_label_red_and_a_claude_one_clears_it(harness) -> None:
    from samdesk_contracts.chrome import MUTED, STATUS_FAIL

    fe = harness.drop("ClaudeCloudFactory")
    label = f"{pin_tag(fe.tag_prefix, 'model', 'in')}::label"
    assert dpg.get_value(label) == "model"
    assert _rgb(dpg.get_item_configuration(label).get("color")) == MUTED[:3]

    attach_model(harness, fe, "grok-4.7")  # the Model node's Cursor provider, cabled in
    harness.wait_until(lambda: dpg.get_value(label) == "model: not anthropic", message="the refusal on the pin")
    assert _rgb(dpg.get_item_configuration(label).get("color")) == STATUS_FAIL[:3]
    model = harness.live_model(fe)
    assert "provider" in model.pin_fault_text and "anthropic" in model.pin_fault_text
    harness.wait_until(lambda: harness.live_model(fe).has_error, message="the node lamp")


def test_the_budget_field_sets_the_parameter_and_refuses_a_bad_value(harness) -> None:
    fe = harness.drop("ClaudeCloudFactory")
    model = harness.live_model(fe)
    assert model.parameters().get("BUDGET_USD", "") == ""

    fe.set("budget", "2.5")
    fe.fire("budget", "2.5")
    harness.settle()
    harness.wait_until(lambda: harness.live_model(fe).parameters().get("BUDGET_USD") == "2.5", message="the budget on the model")

    fe.set("budget", "lots")
    fe.fire("budget", "lots")
    harness.settle()
    harness.wait_until(lambda: fe.get("budget") == "2.5", message="a bad value to put the old one back")
    assert harness.live_model(fe).parameters()["BUDGET_USD"] == "2.5"


def test_the_node_is_exposed_to_the_catalog_and_mcp(mcp) -> None:
    from mcp_harness import text_of

    result = mcp.call_raw("list_catalog")
    assert not result.is_error
    node = {n["name"]: n for n in result.structured_content["nodes"]}["ClaudeCloudFactory"]
    assert node["has_backend"] is True
    assert {p["name"] for p in node["parameters"]} == {"BUDGET_USD", "MAX_DEPTH"}
    assert "Claude Managed Agents" in node["summary"] or "Claude Managed Agents" in text_of(result)

    member_id = mcp.add("ClaudeCloudFactory", "Claude cloud")
    listed = mcp.call("list_actions", {"member_id": member_id})
    by_name = {a["name"]: a for a in listed["actions"]}
    assert set(by_name) == {
        "LIST_QUEUED_ORDERS",
        "LIST_RUNNING_CLOUD_AGENTS",
        "ABORT_CLOUD_AGENT",
        "REMOVE_QUEUED_ORDER",
        "LIST_COMPLETED_ORDERS",
        "DISMISS_COMPLETED_ORDER",
    }
    for name in ("ABORT_CLOUD_AGENT", "REMOVE_QUEUED_ORDER"):
        assert by_name[name]["external"] is True and by_name[name]["destructive"] is True, name
    assert by_name["DISMISS_COMPLETED_ORDER"]["external"] is False
    assert by_name["LIST_COMPLETED_ORDERS"]["read_only"] is True
    assert mcp.action(member_id, "LIST_QUEUED_ORDERS") == []
