"""ClaudeCodeFactory on the canvas (#557): its widgets, the flow, and the MCP catalog.

The canvas is a viewer; the node's model runs in the harness's in-process graph
runner. The agent-host runner and GitHub are the fakes from
``test_claude_code_factory``, driven through the real ``ClaudeCodeManager``
(``test_claude_code_node.Stack``). An order goes in, a PR comes out, and the board
settles. No ``claude`` process, no network, no subscription.
"""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from conftest import attach_model
from samdesk_contracts.wire import claude_code as wire
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import work as work_wire
from samdesk_ui.cables import pin_tag
from test_claude_code_factory import REPO
from test_claude_code_node import LIMIT, Stack
from test_cloudfactory_flow import _rgb, shows_ticket, ticket_labels

pytestmark = pytest.mark.canvas

TITLE = "Document the frame pump reset"


@pytest.fixture
def stack(redis_client, monkeypatch):
    built = Stack(redis_client, monkeypatch)
    yield built
    built.close()


def place(stack: Stack, member_id: str, **extra) -> str:
    """Post an order to the dropped node and let the real manager launch it."""
    stack.manager.set_input_id(member_id)
    stack.manager.ensure_listen()
    order_id = work_wire.new_order_id()
    contract = {
        "order_id": order_id,
        "repo_url": REPO,
        "title": TITLE,
        "instructions": "Explain in the README why the frame pump needs a reset.",
        "who": "anthropic:claude-sonnet-5-5",
        "issue": "7",
        "input_id": member_id,
        **extra,
    }
    work_wire.dispatch_work(stack.redis, member_id, contract)
    return order_id


def test_the_node_draws_its_board_pins_and_fields(harness) -> None:
    fe = harness.drop("ClaudeCodeFactory")

    for suffix in ("queue_list", "live_list", "complete_list", "reject_btn", "abort_btn", "dismiss_btn", "max_depth", "max_agents"):
        assert fe.exists(suffix), suffix
    assert fe.exists("task.in") and fe.exists("model.in")
    assert fe.exists("error_lamp")
    assert not fe.exists("send_btn") and not fe.exists("remote_combo") and not fe.exists("budget")
    from samdesk_contracts.chrome import costume_for

    assert costume_for("ClaudeCodeFactory").title.strip() == "CLAUDE CODE FACTORY"
    assert fe.get("max_agents") == 1


def test_an_order_goes_in_a_pr_comes_out_and_the_board_settles(harness, stack: Stack, redis_client) -> None:
    fe = harness.drop("ClaudeCodeFactory")
    order_id = place(stack, fe.member_id)

    harness.wait_until(lambda: shows_ticket(fe, "queue", TITLE), message="the order on the queued well")
    assert stack.manager.poll_orders() == 1
    harness.wait_until(
        lambda: shows_ticket(fe, "live", TITLE) and not ticket_labels(fe, "queue"),
        message="the launched run on the running well",
    )
    assert redis_client.exists(f"CLAUDECODERUN:cc-{order_id}")

    url = stack.finish_with_pr(order_id)
    stack.poll()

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


def test_a_usage_limit_is_a_failed_row_that_says_why(harness, stack: Stack) -> None:
    fe = harness.drop("ClaudeCodeFactory")
    order_id = place(stack, fe.member_id)
    stack.manager.poll_orders()
    stack.runner.claim(order_id)
    stack.runner.finish(order_id, result=LIMIT, exit_code=1)
    stack.poll()

    harness.wait_until(lambda: shows_ticket(fe, "complete", TITLE), message="the failed order on the complete well")
    from samdesk_contracts.chrome import STATUS_FAIL

    harness.wait_until(
        lambda: fe.user_data(f"complete_lamp_{order_id}") == wire.STATUS_ERROR,
        message="the failed order's lamp state",
    )
    fill = _rgb(dpg.get_item_configuration(fe.tag(f"complete_lamp_{order_id}")).get("fill"))
    assert fill == STATUS_FAIL[:3], "a red lamp"
    harness.wait_until(
        lambda: "usage limit" in str(fe.get(f"complete_title_{order_id}::tip_text") or ""),
        message="the reason on the row's tooltip",
    )
    row = {r["order_id"]: r for r in harness.act(fe, "LIST_COMPLETED_ORDERS")}[order_id]
    assert row["status"] == "error" and row["reason"].startswith("Claude usage limit:")


def test_abort_button_fails_the_running_order(harness, stack: Stack, redis_client) -> None:
    import threading
    import time

    fe = harness.drop("ClaudeCodeFactory")
    order_id = place(stack, fe.member_id)
    stack.manager.poll_orders()
    stack.runner.claim(order_id)
    harness.wait_until(lambda: shows_ticket(fe, "live", TITLE), message="the running run")

    fe.click("abort_btn")
    harness.wait_until(
        lambda: any(
            f["order_id"] == order_id and f["status"] == "error"
            for _i, f in redis_client.xrange(cloud_wire.CLOUDFINISHED_STREAM)
        ),
        message="CLOUDFINISHED error for the aborted run",
    )

    def confirm() -> None:  # the runner kills the slot and confirms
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
    assert stack.control.cancel_path(order_id).exists()
    harness.wait_until(lambda: shows_ticket(fe, "complete", TITLE), message="the aborted order as failed")


def test_a_cursor_model_on_the_pin_turns_the_label_red_and_a_claude_one_clears_it(harness) -> None:
    from samdesk_contracts.chrome import MUTED, STATUS_FAIL

    fe = harness.drop("ClaudeCodeFactory")
    label = f"{pin_tag(fe.tag_prefix, 'model', 'in')}::label"
    assert dpg.get_value(label) == "model"
    assert _rgb(dpg.get_item_configuration(label).get("color")) == MUTED[:3]

    attach_model(harness, fe, "grok-4.7")  # the Model node's Cursor provider, cabled in
    harness.wait_until(lambda: dpg.get_value(label) == "model: not anthropic", message="the refusal on the pin")
    assert _rgb(dpg.get_item_configuration(label).get("color")) == STATUS_FAIL[:3]
    model = harness.live_model(fe)
    assert "provider" in model.pin_fault_text and "anthropic" in model.pin_fault_text
    harness.wait_until(lambda: harness.live_model(fe).has_error, message="the node lamp")


def test_the_agents_field_sets_the_parameter_and_clamps_it(harness) -> None:
    fe = harness.drop("ClaudeCodeFactory")
    assert harness.live_model(fe).parameters().get("MAX_AGENTS", "") in ("", "1")

    fe.set("max_agents", 3)
    fe.fire("max_agents", 3)
    harness.settle()
    harness.wait_until(lambda: harness.live_model(fe).parameters().get("MAX_AGENTS") == "3", message="the count on the model")

    fe.set("max_agents", 9)
    fe.fire("max_agents", 9)
    harness.settle()
    harness.wait_until(lambda: harness.live_model(fe).parameters().get("MAX_AGENTS") == "4", message="agent-host's four slots")
    harness.wait_until(lambda: fe.get("max_agents") == 4, message="the field to show the clamp")


def test_the_graph_keeps_every_launch_parameter(harness) -> None:
    """The view reports all the declared parameters, so saving a graph does not drop the ones with no field."""
    fe = harness.drop("ClaudeCodeFactory")
    harness.live_model(fe).set_parameters({"RUN_TIMEOUT_MIN": "30", "MAX_TURNS": "50"})
    harness.settle()
    from claude_code_frontend.app import read_parameters

    harness.wait_until(
        lambda: read_parameters(fe.tag_prefix).get("RUN_TIMEOUT_MIN") == "30", message="the timeout in the saved values"
    )
    saved = read_parameters(fe.tag_prefix)
    assert saved["MAX_TURNS"] == "50" and saved["MAX_AGENTS"] == "1" and "MAX_DEPTH" in saved


def test_the_node_is_exposed_to_the_catalog_and_mcp(mcp) -> None:
    from mcp_harness import text_of

    result = mcp.call_raw("list_catalog")
    assert not result.is_error
    node = {n["name"]: n for n in result.structured_content["nodes"]}["ClaudeCodeFactory"]
    assert node["has_backend"] is True
    assert {p["name"] for p in node["parameters"]} == {"MAX_AGENTS", "RUN_TIMEOUT_MIN", "MAX_TURNS", "MAX_DEPTH"}
    assert "Claude Code" in node["summary"] or "Claude Code" in text_of(result)

    member_id = mcp.add("ClaudeCodeFactory", "Claude code")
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
