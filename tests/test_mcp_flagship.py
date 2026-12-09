"""The flagship: an agent builds, explains, runs, and saves a ticket workflow.

Everything goes through the real SDK client over Streamable HTTP, and MCP
talks to the graph's runner directly over Redis: the Supervisor in the test
spawns the real runner for ``bug-intake`` (``tests/runner_fake_gh.py``, the
runner module with a canned GitHub installed in its own process). The
factory's back-end is the Supervisor's sleeper process, the factory's WORK
channel is a listener in the test Redis; no external action reaches anything
real. The canvas only shows the graph, for ``screenshot``. Every Dear PyGui
call is checked to be on the frame thread for the whole run.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from mcp_harness import guard_frame_thread, images_of, text_of

pytestmark = pytest.mark.canvas

REPO = "https://github.com/acme/widgets"
MODEL = "grok-4.7 effort=xhigh"
RUNNER_WITH_FAKE_GH = Path(__file__).with_name("runner_fake_gh.py")
GRAPH = "bug-intake"


def test_agent_builds_runs_and_saves_a_ticket_workflow(
    mcp_harness, mcp, runner_stack, redis_client, workorders, monkeypatch, artifacts_dir, tmp_path
) -> None:
    from samdesk_contracts.log_session import session_log_path
    from samdesk_contracts.wire import work as work_wire
    from samdesk_contracts.wire.signal import FieldInbox
    from samdesk_ui.capture import png_size

    violations = guard_frame_thread(monkeypatch)
    monkeypatch.setenv(
        "SAMDESK_TEST_GH_ISSUES",
        json.dumps(
            [
                {"number": 41, "title": "Crash when the list is empty", "body": "Open the app with no items."},
                {"number": 42, "title": "Typo on the settings page", "body": ""},
            ]
        ),
    )
    monkeypatch.setattr(
        runner_stack.supervisor.runners,
        "command",
        lambda graph: [sys.executable, str(RUNNER_WITH_FAKE_GH), "--graph", graph],
    )
    mcp.graph = GRAPH
    calls: list[str] = []

    def call(tool: str, args: dict | None = None) -> dict:
        calls.append(tool)
        return mcp.call(tool, args)

    def add(node: str, nickname: str, **extra) -> str:
        return call("add_node", {"node": node, "nickname": nickname, **extra})["member_id"]

    def cable(src: str, src_pin: str, dst: str, dst_pin: str) -> None:
        call("connect", {"src_member_id": src, "src_pin": src_pin, "dst_member_id": dst, "dst_pin": dst_pin})

    def rows_of(node: dict) -> list[str]:
        return [row["text"] for well in node["lists"] if well["name"] == "rows" for row in well["rows"]]

    # --- build ---
    created = call("new_graph", {"graph": GRAPH})
    assert created["name"] == GRAPH and created["started"] is True and created["members"] == 0
    catalog = {n["name"]: n for n in call("list_catalog")["nodes"]}
    assert catalog["IssueSelector"]["summary"].startswith("Lists open GitHub issues")
    repo = add("GhAccessNode", "Repo", parameters={"GIT_URL": REPO})
    intake = add("IssueSelector", "Bug intake")
    stage = add("TaskStage", "Stage")
    coder = add("Model", "Coder")
    factory = add("CursorCloudFactory", "Cloud agents")
    cable(repo, "repo", intake, "repo")
    cable(intake, "work_order", stage, "work_order")
    cable(coder, "model", stage, "model")
    cable(stage, "task", factory, "task")
    assert call("wait", {"member_id": factory, "backend_running": True, "seconds": 20})["met"]

    # --- arrange and explain ---
    call("arrange")
    members = {m["member_id"]: m for m in call("get_graph")["members"]}
    x = {mid: members[mid]["position"][0] for mid in members}
    assert x[repo] < x[intake] < x[stage] < x[factory] and x[coder] < x[stage]
    assert call("wait", {"member_id": repo, "lamp_state": "success", "seconds": 15})["met"]

    described = call("describe_graph")
    text = described["text"]
    assert described["needs_attention"] == [], text
    assert text.rstrip().endswith("Needs attention: nothing.")
    spots = [text.index(f"‘{name}’") for name in ("Repo", "Bug intake", "Stage", "Cloud agents")]
    assert spots == sorted(spots), text
    assert text.index("‘Coder’ (Model):") < text.index("‘Stage’ (TaskStage):")
    assert described["order"].index(repo) < described["order"].index(intake) < described["order"].index(stage)
    assert described["order"][-1] == factory
    assert "uses the repo from ‘Repo’ (GhAccessNode)" in text
    assert "sends the work order to ‘Stage’ (TaskStage)" in text
    assert "hands the task to ‘Cloud agents’ (CursorCloudFactory)" in text
    assert f"GIT_URL={REPO}" in text

    # --- run, against fakes ---
    heard = FieldInbox(redis_client, work_wire.work_channel(factory))
    heard.listen()

    calls.append("call_action")
    assert mcp.action(coder, "SELECT_MODEL", {"model": MODEL}) is True
    calls.append("call_action")
    assert mcp.action(coder, "USE_MODEL", {"model": MODEL}) is True
    calls.append("call_action")
    assert mcp.action(intake, "POLL_REMOTE") is None
    polled = call("wait", {"member_id": intake, "status_contains": "2 agent-ready issue", "seconds": 15})
    assert polled["met"], json.dumps(polled["node"])
    calls.append("call_action")
    tickets = mcp.action(intake, "LIST_TICKETS")
    assert [(t["id"], t["title"]) for t in tickets] == [
        ("41", "Crash when the list is empty"),
        ("42", "Typo on the settings page"),
    ]
    calls.append("call_action")
    assert mcp.action(intake, "SEND_TICKETS", {"ticket_id": "41"}) is True

    def delivered() -> bool:
        rows = [f for _id, f in workorders() if f.get("input_id") == factory]
        return len(rows) == 1 and rows[0].get("when") == "now"

    mcp_harness.wait_until(delivered, message="the work order to reach the factory")
    (order,) = [f for _id, f in workorders() if f.get("input_id") == factory]
    assert order["repo_url"] == REPO and order["what"] == REPO
    assert order["issue"] == "41"
    assert order["title"] == "Crash when the list is empty"
    assert order["instructions"] == "Open the app with no items."
    assert order["model"] == MODEL and order["who"] == MODEL
    assert order["graph"] == GRAPH
    assert order["graphtype"] == "CursorCloudFactory"
    assert heard.drain(timeout=2.0), "the factory's channel never heard the order"

    # The dispatched ticket has left the list; the other is still offered.
    node = call("read_node", {"member_id": intake})
    assert rows_of(node) == ["Typo on the settings page"], node
    assert node["status"] == {
        "text": "WORK_ORDER mode · Dispatched #41 → 1 WORK",
        "tone": "pending",
    }
    calls.append("call_action")
    assert [t["id"] for t in mcp.action(intake, "LIST_TICKETS")] == ["42"]
    stage_face = call("read_node", {"member_id": stage})
    assert stage_face["last_error"] == ""

    # --- show: the canvas, which a person points at the graph ---
    mcp_harness.view_graph(GRAPH)
    mcp_harness.settle()
    calls.append("screenshot")
    shot = mcp.call_raw("screenshot", {"target": "graph"})
    (png,) = images_of(shot)
    width, height = png_size(png)
    assert (width, height) == (shot.structured_content["width"], shot.structured_content["height"])
    assert shot.structured_content["graph"] == GRAPH
    assert width > 600 and height > 150 and len(png) > 5000
    (artifacts_dir / "flagship.png").write_bytes(png)

    # --- save and reload ---
    saved = call("save_graph")
    assert saved["members"] == 5 and saved["cables"] == 4
    before = call("get_graph")
    call("close_graph")
    assert GRAPH not in call("list_graphs")["running"]
    call("open_graph", {"graph": GRAPH})
    after = call("get_graph")

    def shape(graph: dict) -> tuple:
        return (
            sorted((m["member_id"], m["node"], m["nickname"], tuple(m["position"])) for m in graph["members"]),
            sorted(json.dumps(c, sort_keys=True) for c in graph["cables"]),
        )

    assert shape(after) == shape(before)
    reloaded = {m["member_id"]: m for m in after["members"]}
    assert reloaded[repo]["parameters"]["GIT_URL"] == REPO
    assert reloaded[coder]["parameters"]["CHOSEN"] == MODEL

    # --- the audit log has every call, in order ---
    lines = [
        line.split(" call ", 1)[1].split(" ", 1)[0]
        for line in session_log_path("mcp").read_text(encoding="utf-8").splitlines()
        if " call " in line
    ]
    assert lines == calls
    assert all("-> ok" in line for line in session_log_path("mcp").read_text(encoding="utf-8").splitlines() if " call " in line)
    backups = list((tmp_path / "graphs" / ".mcp-backup").iterdir())
    assert any(b.name.endswith(f"-{GRAPH}.json") for b in backups)

    # --- nothing touched Dear PyGui off the frame thread ---
    assert violations == []


def test_read_only_server_blocks_the_whole_build(mcp_harness, mcp, monkeypatch) -> None:
    monkeypatch.setenv("SAMDESK_MCP_READONLY", "1")
    tools = mcp.run(lambda c: c.list_tools()).tools
    for tool in tools:
        if tool.annotations.read_only_hint:
            continue
        result = mcp.call_raw(tool.name, {})
        assert result.is_error, tool.name
        # Refused for being read-only, or for its arguments; never run.
        assert "read-only" in text_of(result) or "Bad arguments" in text_of(result), tool.name
    assert mcp.call("get_graph")["members"] == []
    described = mcp.call("describe_graph")
    assert "The graph is empty" in described["text"]
