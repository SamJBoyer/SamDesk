"""The flagship: an agent builds, explains, runs, and saves a ticket workflow.

Everything goes through the real SDK client over Streamable HTTP. GitHub is
``fake_gh``; the factory's back-end is a registry row and a listener in the
test Redis; no external action reaches anything real. Every Dear PyGui call
is checked to be on the frame thread for the whole run.
"""

from __future__ import annotations

import json
import os

import pytest

from mcp_harness import guard_frame_thread, images_of, text_of

pytestmark = pytest.mark.canvas

REPO = "https://github.com/acme/widgets"
MODEL = "grok-4.7 effort=xhigh"


def _fake_running_backend(redis_client, endpoint: str, member_id: str) -> None:
    """What the Supervisor records for a live back-end of ``member_id``."""
    uid = f"uid-{member_id}"
    redis_client.hset(
        f"RUNNINGNODES:{uid}",
        mapping={
            "node_endpoint": endpoint,
            "unique_id": uid,
            "parameters": json.dumps({"MEMBER_ID": member_id}),
            "PID": str(os.getpid()),
            "status": "running",
        },
    )
    redis_client.hset(f"NODEHB:{uid}", mapping={"pid": str(os.getpid()), "unique_id": uid, "node": endpoint})


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="MCP graph construction needs synchronous runner replies (follow-up to #492)")
def test_agent_builds_runs_and_saves_a_ticket_workflow(
    mcp_harness, mcp, fake_gh, redis_client, workorders, monkeypatch, artifacts_dir, tmp_path
) -> None:
    from samdesk_contracts.log_session import session_log_path
    from samdesk_contracts.wire import work as work_wire
    from samdesk_contracts.wire.signal import FieldInbox
    from samdesk_ui.capture import png_size

    violations = guard_frame_thread(monkeypatch)
    fake_gh.add_issue(41, "Crash when the list is empty", "Open the app with no items.")
    fake_gh.add_issue(42, "Typo on the settings page")
    calls: list[str] = []

    def call(tool: str, args: dict | None = None) -> dict:
        calls.append(tool)
        return mcp.call(tool, args)

    def add(node: str, nickname: str, **extra) -> str:
        return call("add_node", {"node": node, "nickname": nickname, **extra})["member_id"]

    def cable(src: str, src_pin: str, dst: str, dst_pin: str) -> None:
        call("connect", {"src_member_id": src, "src_pin": src_pin, "dst_member_id": dst, "dst_pin": dst_pin})

    # --- build ---
    assert call("new_graph", {"name": "bug-intake"})["name"] == "bug-intake"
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
    _fake_running_backend(redis_client, "CursorCloudFactory", factory)

    # --- arrange and explain ---
    call("arrange")
    members = {m["member_id"]: m for m in call("get_graph")["members"]}
    x = {mid: members[mid]["position"][0] for mid in members}
    assert x[repo] < x[intake] < x[stage] < x[factory] and x[coder] < x[stage]
    assert call("wait", {"member_id": repo, "lamp_state": "success", "seconds": 10})["met"]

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
    import task_stage_app

    assert task_stage_app.ensure_listen(f"samdesk::{stage}")
    heard = FieldInbox(redis_client, work_wire.work_channel(factory))
    heard.listen()

    calls.append("call_action")
    assert mcp.action(coder, "SELECT_MODEL", {"model": MODEL}) is True
    calls.append("call_action")
    assert mcp.action(coder, "USE_MODEL", {"model": MODEL}) is True
    calls.append("call_action")
    assert mcp.action(intake, "POLL_REMOTE") is None
    polled = call("wait", {"member_id": intake, "status_contains": "2 agent-ready issue", "seconds": 10})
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
    assert order["instructions"] == "Act on #41.\n\nOpen the app with no items."
    assert order["model"] == MODEL and order["who"] == MODEL
    assert order["graph"] == "bug-intake"
    assert order["graphtype"] == "CursorCloudFactory"
    assert heard.drain(timeout=2.0), "the factory's channel never heard the order"

    # The dispatched ticket has left the board; the other is still offered.
    node = call("read_node", {"member_id": intake})
    rows = [row["text"] for well in node["lists"] for row in well["rows"]]
    assert rows == ["Typo on the settings page"], node
    assert node["status"] == {
        "text": "WORK_ORDER mode · Dispatched #41 → 1 WORK",
        "tone": "pending",
    }
    calls.append("call_action")
    assert [t["id"] for t in mcp.action(intake, "LIST_TICKETS")] == ["42"]
    stage_face = call("read_node", {"member_id": stage})
    assert stage_face["last_error"] == ""

    # --- show ---
    calls.append("screenshot")
    shot = mcp.call_raw("screenshot", {"target": "graph"})
    (png,) = images_of(shot)
    width, height = png_size(png)
    assert (width, height) == (shot.structured_content["width"], shot.structured_content["height"])
    assert width > 600 and height > 150 and len(png) > 5000
    (artifacts_dir / "flagship.png").write_bytes(png)

    # --- save and reload ---
    saved = call("save_graph")
    assert saved["members"] == 5 and saved["cables"] == 4
    before = call("get_graph")
    assert before["dirty"] is False
    call("open_graph", {"name": "graph"})
    assert call("get_graph")["members"] == []
    call("open_graph", {"name": "bug-intake"})
    mcp_harness.pump(5)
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
    assert after["dirty"] is False, after["unsaved_changes"]

    # --- the audit log has every call, in order ---
    lines = [
        line.split(" call ", 1)[1].split(" ", 1)[0]
        for line in session_log_path("mcp").read_text(encoding="utf-8").splitlines()
        if " call " in line
    ]
    assert lines == calls
    assert all("-> ok" in line for line in session_log_path("mcp").read_text(encoding="utf-8").splitlines() if " call " in line)
    backups = list((tmp_path / "graphs" / ".mcp-backup").iterdir())
    assert any(b.name.endswith("-bug-intake.json") for b in backups)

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
    assert mcp_harness.model.members == {}
    described = mcp.call("describe_graph")
    assert "The board is empty" in described["text"]
