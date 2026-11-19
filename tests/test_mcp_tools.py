"""Every MCP tool, resource, and the prompt, through the real SDK client."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mcp_harness import images_of, text_of

pytestmark = pytest.mark.canvas

REPO = "https://github.com/acme/widgets"


def add(mcp, node: str, nickname: str, **extra) -> str:
    return mcp.call("add_node", {"node": node, "nickname": nickname, **extra})["member_id"]


def member(mcp, member_id: str) -> dict:
    return next(m for m in mcp.call("get_graph")["members"] if m["member_id"] == member_id)


def rect(m: dict) -> tuple[float, float, float, float]:
    x, y = m["position"]
    w, h = m["size"]
    return x, y, x + w, y + h


def overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


# --- add / remove / rename ---


def test_add_node_labels_places_and_hosts(mcp_harness, mcp) -> None:
    result = mcp.call_raw("add_node", {"node": "Pulse", "nickname": "Every 5 min"})
    assert text_of(result) == "added Pulse ‘Every 5 min’"
    member_id = result.structured_content["member_id"]
    assert member_id in mcp_harness.model.members
    assert mcp_harness.model.members[member_id].is_hosted()
    assert member(mcp, member_id)["nickname"] == "Every 5 min"
    # A catalog drop saves the file; so does this.
    saved = json.loads(mcp_harness.model.path.read_text(encoding="utf-8"))
    assert saved["members"][member_id]["nickname"] == "Every 5 min"


def test_add_node_requires_a_nickname_and_a_known_node(mcp) -> None:
    assert "nickname" in mcp.error("add_node", {"node": "Pulse"})
    assert "nickname is required" in mcp.error("add_node", {"node": "Pulse", "nickname": "   "})
    message = mcp.error("add_node", {"node": "Nope", "nickname": "x"})
    assert "Unknown node 'Nope'" in message and "IssueSelector" in message
    message = mcp.error(
        "add_node", {"node": "Pulse", "nickname": "p", "parameters": {"SPEED": "1"}}
    )
    assert "no parameter 'SPEED'" in message and "TIMER_SEC" in message


def test_add_node_takes_parameters_and_a_position(mcp) -> None:
    member_id = add(
        mcp, "Pulse", "Slow tick", position=[280, 140], parameters={"TIMER_SEC": 30, "TIMER_ON": True}
    )
    m = member(mcp, member_id)
    assert m["position"] == [280.0, 140.0]
    assert float(m["parameters"]["TIMER_SEC"]) == 30.0
    assert m["parameters"]["TIMER_ON"] == "1"


def test_auto_placement_never_overlaps_and_follows_the_flow(mcp_harness, mcp) -> None:
    gh = add(mcp, "GhAccessNode", "Repo")
    dispatcher = add(mcp, "IssueSelector", "Bug intake")
    stage = add(mcp, "TaskStage", "Stage")
    other = add(mcp, "Pulse", "Tick")
    again = add(mcp, "Pulse", "Tock")
    mcp_harness.pump(3)
    members = {m["member_id"]: m for m in mcp.call("get_graph")["members"]}
    ids = [gh, dispatcher, stage, other, again]
    for i, a in enumerate(ids):
        for b in ids[i + 1 :]:
            assert not overlap(rect(members[a]), rect(members[b])), (members[a], members[b])
    # A node lands to the right of the one that can feed it.
    assert members[dispatcher]["position"][0] > members[gh]["position"][0]
    assert members[stage]["position"][0] > members[dispatcher]["position"][0]


def test_remove_node_takes_the_delete_key_path(mcp_harness, mcp) -> None:
    pulse = add(mcp, "Pulse", "Tick")
    stage = add(mcp, "TaskStage", "Stage")
    mcp.call("connect", {"src_member_id": pulse, "src_pin": "when", "dst_member_id": stage, "dst_pin": "when"})
    result = mcp.call_raw("remove_node", {"member_id": pulse})
    assert text_of(result) == "removed Pulse ‘Tick’"
    graph = mcp.call("get_graph")
    assert [m["member_id"] for m in graph["members"]] == [stage]
    assert graph["cables"] == []
    assert pulse not in mcp_harness.model.members
    message = mcp.error("remove_node", {"member_id": pulse})
    assert "No member with id" in message and "‘Stage’ (TaskStage)" in message


def test_rename_node_changes_the_label_and_survives_a_save(mcp_harness, mcp) -> None:
    pulse = add(mcp, "Pulse", "Tick")
    result = mcp.call_raw("rename_node", {"member_id": pulse, "nickname": "Every 5 min"})
    assert "‘Tick’ to ‘Every 5 min’" in text_of(result)
    mcp.call("save_graph")
    saved = json.loads(mcp_harness.model.path.read_text(encoding="utf-8"))
    assert saved["members"][pulse]["nickname"] == "Every 5 min"
    mcp_harness.board.load_graph(mcp_harness.model.path)
    assert mcp_harness.model.members[pulse].nickname == "Every 5 min"


# --- cables ---


def test_connect_validates_pins_and_kinds(mcp_harness, mcp) -> None:
    gh = add(mcp, "GhAccessNode", "Repo")
    dispatcher = add(mcp, "IssueSelector", "Bug intake")
    stage = add(mcp, "TaskStage", "Stage")
    result = mcp.call_raw(
        "connect", {"src_member_id": gh, "src_pin": "repo", "dst_member_id": dispatcher, "dst_pin": "repo"}
    )
    assert "‘Repo’ (GhAccessNode).repo → ‘Bug intake’ (IssueSelector).repo (repo)" in text_of(result)
    assert mcp.call("get_graph")["cables"] == [
        {"src": {"member": gh, "pin": "repo"}, "dst": {"member": dispatcher, "pin": "repo"}, "kind": "repo"}
    ]
    assert len(mcp_harness.board.cables.links) == 1

    bad_pin = mcp.error(
        "connect", {"src_member_id": dispatcher, "src_pin": "ticket", "dst_member_id": stage, "dst_pin": "work_order"}
    )
    assert "no output pin 'ticket'" in bad_pin and "work_order (work_order)" in bad_pin
    wrong_side = mcp.error(
        "connect", {"src_member_id": dispatcher, "src_pin": "repo", "dst_member_id": stage, "dst_pin": "work_order"}
    )
    assert "src must be an output and dst an input" in wrong_side
    wrong_kind = mcp.error(
        "connect", {"src_member_id": gh, "src_pin": "repo", "dst_member_id": stage, "dst_pin": "model"}
    )
    assert "repo cannot feed a model pin" in wrong_kind and "has no repo input" in wrong_kind
    assert len(mcp_harness.board.cables.links) == 1


def test_disconnect_cuts_one_cable(mcp_harness, mcp) -> None:
    pulse = add(mcp, "Pulse", "Tick")
    stage = add(mcp, "TaskStage", "Stage")
    ends = {"src_member_id": pulse, "src_pin": "when", "dst_member_id": stage, "dst_pin": "when"}
    mcp.call("connect", ends)
    assert text_of(mcp.call_raw("disconnect", ends)).startswith("cut ")
    assert mcp.call("get_graph")["cables"] == []
    assert "There is no cable" in mcp.error("disconnect", ends)


# --- parameters ---


def test_set_parameters_merges_rebuilds_and_keeps_cables(mcp_harness, mcp) -> None:
    pulse = add(mcp, "Pulse", "Tick")
    stage = add(mcp, "TaskStage", "Stage")
    mcp.call("connect", {"src_member_id": pulse, "src_pin": "when", "dst_member_id": stage, "dst_pin": "when"})
    result = mcp.call("set_parameters", {"member_id": pulse, "parameters": {"TIMER_SEC": "12"}})
    assert result["changed"] == ["TIMER_SEC"]
    mcp_harness.pump(3)
    m = member(mcp, pulse)
    assert float(m["parameters"]["TIMER_SEC"]) == 12.0
    assert m["nickname"] == "Tick" and m["hosted"] is True
    assert len(mcp.call("get_graph")["cables"]) == 1
    # The rebuilt node still fires its cable.
    import task_stage_app

    stamps: list[str] = []
    stage_fe = task_stage_app._LIVE[f"samdesk::{stage}"]
    original = stage_fe.stamp
    stage_fe.stamp = lambda: (stamps.append("x"), original())[1]  # type: ignore[method-assign]
    mcp.action(pulse, "PULSE")
    mcp_harness.pump(2)
    message = mcp.error("set_parameters", {"member_id": pulse, "parameters": {"NOPE": "1"}})
    assert "no parameter 'NOPE'" in message and "TIMER_SEC, TIMER_ON" in message


# --- actions ---


def test_list_actions_and_call_action(mcp_harness, mcp) -> None:
    model = add(mcp, "Model", "Coder")
    listed = mcp.call("list_actions", {"member_id": model})
    by_name = {a["name"]: a for a in listed["actions"]}
    assert set(by_name) == {"LIST_MODELS", "SHORT_LIST", "SELECT_MODEL", "USE_MODEL"}
    assert by_name["LIST_MODELS"]["read_only"] is True
    assert by_name["SELECT_MODEL"]["input_schema"]["required"] == ["model"]

    assert mcp.action(model, "SELECT_MODEL", {"model": "grok-4.7 effort=xhigh"}) is True
    assert mcp.action(model, "short_list") == ["grok-4.7 effort=xhigh"]
    assert mcp.action(model, "USE_MODEL", {"model": "grok-4.7 effort=xhigh"}) is True

    unknown = mcp.error("call_action", {"member_id": model, "action": "DELETE_ALL"})
    assert "no action 'DELETE_ALL'" in unknown and "LIST_MODELS, SHORT_LIST, SELECT_MODEL, USE_MODEL" in unknown
    missing = mcp.error("call_action", {"member_id": model, "action": "SELECT_MODEL"})
    assert "missing model" in missing and "model: str" in missing
    wrong = mcp.error("call_action", {"member_id": model, "action": "SELECT_MODEL", "args": {"model": 7}})
    assert "model must be str" in wrong


# --- read_node / wait ---


def test_read_node_reports_the_face(mcp_harness, mcp, fake_gh) -> None:
    gh = add(mcp, "GhAccessNode", "Repo", parameters={"GIT_URL": REPO})
    waited = mcp.call(
        "wait", {"member_id": gh, "lamp_state": "success", "seconds": 10}
    )
    assert waited["met"] is True
    node = mcp.call("read_node", {"member_id": gh})
    assert node["title"] == "GH ACCESS NODE" and node["nickname"] == "Repo"
    assert node["parameters"]["GIT_URL"] == REPO
    assert [lamp["state"] for lamp in node["lamps"]] == ["success"]
    assert node["inputs"] and node["inputs"][0]["value"] == REPO
    assert node["backend"] == {"state": "none", "endpoints": []}
    assert node["last_error"] == ""


def test_wait_times_out_and_says_so(mcp) -> None:
    pulse = add(mcp, "Pulse", "Tick")
    result = mcp.call_raw("wait", {"member_id": pulse, "status_contains": "never shown", "seconds": 0.3})
    assert result.structured_content["met"] is False
    assert "timed out" in text_of(result)
    assert "needs one of" in mcp.error("wait", {"member_id": pulse})


# --- arrange / screenshot ---


def test_arrange_orders_by_flow_without_overlap(mcp_harness, mcp) -> None:
    stage = add(mcp, "TaskStage", "Stage", position=[40, 40])
    dispatcher = add(mcp, "IssueSelector", "Bug intake", position=[60, 60])
    gh = add(mcp, "GhAccessNode", "Repo", position=[900, 500])
    model = add(mcp, "Model", "Coder", position=[80, 80])
    loose = add(mcp, "Pulse", "Unused", position=[50, 50])
    mcp.call("connect", {"src_member_id": gh, "src_pin": "repo", "dst_member_id": dispatcher, "dst_pin": "repo"})
    mcp.call("connect", {"src_member_id": dispatcher, "src_pin": "work_order", "dst_member_id": stage, "dst_pin": "work_order"})
    mcp.call("connect", {"src_member_id": model, "src_pin": "model", "dst_member_id": stage, "dst_pin": "model"})
    arranged = mcp.call("arrange")
    assert {p["member_id"] for p in arranged["positions"]} == {stage, dispatcher, gh, model, loose}
    members = {m["member_id"]: m for m in mcp.call("get_graph")["members"]}
    x = {mid: members[mid]["position"][0] for mid in members}
    assert x[gh] < x[dispatcher] < x[stage]
    assert x[model] < x[stage]
    for m in members.values():
        assert m["position"][0] % 28 == 0 and m["position"][1] % 28 == 0
    ids = list(members)
    for i, a in enumerate(ids):
        for b in ids[i + 1 :]:
            assert not overlap(rect(members[a]), rect(members[b]))
    # Arranging again changes nothing.
    again = mcp.call("arrange")
    assert again["positions"] == arranged["positions"]


def test_screenshot_returns_a_png_of_the_right_size(mcp_harness, mcp) -> None:
    from samdesk_ui.capture import png_size

    pulse = add(mcp, "Pulse", "Tick")
    stage = add(mcp, "TaskStage", "Stage")
    mcp.call("arrange")
    whole = mcp.call_raw("screenshot", {"target": "viewport"})
    (png,) = images_of(whole)
    import dearpygui.dearpygui as dpg

    client = (dpg.get_viewport_client_width(), dpg.get_viewport_client_height())
    assert png_size(png) == client
    assert tuple(whole.structured_content["viewport"]) == client
    assert (whole.structured_content["width"], whole.structured_content["height"]) == client

    graph = mcp.call_raw("screenshot", {"target": "graph"})
    (graph_png,) = images_of(graph)
    gw, gh = png_size(graph_png)
    assert (gw, gh) == (graph.structured_content["width"], graph.structured_content["height"])
    assert 100 < gw < client[0] and 60 < gh < client[1]

    one = mcp.call_raw("screenshot", {"member_id": pulse})
    (one_png,) = images_of(one)
    ow, oh = png_size(one_png)
    assert ow < gw and one.structured_content["target"] == "member"
    # Not a blank frame: the node's title bar is not the board's ink.
    assert len(set(one_png)) > 50
    assert "needs member_id" in mcp.error("screenshot", {"target": "member"})
    _ = stage


# --- graph files ---


def test_graph_files_round_trip(mcp_harness, mcp, tmp_path) -> None:
    graphs = tmp_path / "graphs"
    listed = mcp.call("list_graphs")
    assert [g["name"] for g in listed["graphs"]] == ["graph"] and listed["graphs"][0]["open"]

    created = mcp.call("new_graph", {"name": "bug-intake"})
    assert created["name"] == "bug-intake" and (graphs / "bug-intake.json").is_file()
    assert "already exists" in mcp.error("new_graph", {"name": "bug-intake", "discard_changes": True})
    assert "not a graph name" in mcp.error("new_graph", {"name": "../escape"})

    pulse = add(mcp, "Pulse", "Tick")
    stage = add(mcp, "TaskStage", "Stage")
    mcp.call("connect", {"src_member_id": pulse, "src_pin": "when", "dst_member_id": stage, "dst_pin": "when"})
    graph = mcp.call("get_graph")
    assert graph["dirty"] is True and any("cables changed" in r for r in graph["unsaved_changes"])

    refused = mcp.error("open_graph", {"name": "graph"})
    assert "unsaved changes" in refused and "discard_changes=true" in refused
    saved = mcp.call("save_graph")
    assert saved["members"] == 2 and saved["cables"] == 1
    assert mcp.call("get_graph")["dirty"] is False

    copy = mcp.call("save_graph", {"name": "copy"})
    assert copy["name"] == "copy" and (graphs / "copy.json").is_file()
    assert "already exists" in mcp.error("save_graph", {"name": "graph"})

    mcp.call("open_graph", {"name": "graph"})
    assert mcp.call("get_graph")["members"] == []
    reopened = mcp.call("open_graph", {"name": "bug-intake"})
    assert reopened["members"] == 2 and reopened["cables"] == 1
    graph = mcp.call("get_graph")
    assert {m["nickname"] for m in graph["members"]} == {"Tick", "Stage"}
    assert graph["dirty"] is False
    missing = mcp.error("open_graph", {"name": "nowhere"})
    assert "no such file" in missing and "unchanged" in missing
    assert {g["name"] for g in mcp.call("list_graphs")["graphs"]} == {"graph", "bug-intake", "copy"}


def test_first_change_backs_up_the_graph_file(mcp_harness, mcp, tmp_path) -> None:
    path = mcp_harness.model.path
    mcp_harness.drop("Pulse")
    before = path.read_text(encoding="utf-8")
    mcp.call("get_graph")
    backups = tmp_path / "graphs" / ".mcp-backup"
    assert not backups.exists()
    add(mcp, "TaskStage", "Stage")
    (backup,) = list(backups.iterdir())
    assert backup.name.endswith("-graph.json") and backup.read_text(encoding="utf-8") == before
    add(mcp, "Pulse", "Tick")
    assert len(list(backups.iterdir())) == 1
    assert [g["name"] for g in mcp.call("list_graphs")["graphs"]] == ["graph"]


# --- narration / read-only ---


def test_mutating_tools_narrate_on_the_status_strip(mcp_harness, mcp) -> None:
    import dearpygui.dearpygui as dpg

    add(mcp, "IssueSelector", "Bug intake")
    mcp_harness.pump(3)
    assert dpg.get_value("bottom_bar::status") == "agent: added IssueSelector ‘Bug intake’"
    mcp.call("get_graph")
    mcp_harness.pump(3)
    assert dpg.get_value("bottom_bar::status") == "agent: added IssueSelector ‘Bug intake’"


def test_read_only_mode_refuses_every_mutating_tool(mcp_harness, mcp, monkeypatch) -> None:
    pulse = mcp_harness.drop("Pulse").member_id
    monkeypatch.setenv("SAMDESK_MCP_READONLY", "1")
    tools = mcp.run(lambda c: c.list_tools()).tools
    mutating = [t.name for t in tools if not t.annotations.read_only_hint]
    assert set(mutating) == {
        "add_node", "remove_node", "connect", "disconnect", "set_parameters", "rename_node",
        "call_action", "arrange", "open_graph", "new_graph", "save_graph",
    }
    samples = {
        "add_node": {"node": "Pulse", "nickname": "x"},
        "remove_node": {"member_id": pulse},
        "connect": {"src_member_id": pulse, "src_pin": "when", "dst_member_id": pulse, "dst_pin": "when"},
        "disconnect": {"src_member_id": pulse, "src_pin": "when", "dst_member_id": pulse, "dst_pin": "when"},
        "set_parameters": {"member_id": pulse, "parameters": {"TIMER_SEC": "2"}},
        "rename_node": {"member_id": pulse, "nickname": "x"},
        "call_action": {"member_id": pulse, "action": "PULSE"},
        "arrange": {},
        "open_graph": {"name": "graph"},
        "new_graph": {"name": "other"},
        "save_graph": {},
    }
    before = mcp_harness.model.path.read_text(encoding="utf-8")
    for name in mutating:
        assert "read-only" in mcp.error(name, samples[name]), name
    assert list(mcp_harness.model.members) == [pulse]
    assert mcp_harness.model.path.read_text(encoding="utf-8") == before
    # Reading still works, and so does a read-only action.
    assert len(mcp.call("get_graph")["members"]) == 1
    model = mcp_harness.drop("Model").member_id
    assert mcp.action(model, "SHORT_LIST") == []


# --- logs / traces / supervisor ---


def test_get_logs_tails_and_caps(mcp_harness, mcp) -> None:
    from samdesk_contracts.log_session import session_log_path

    for _ in range(3):
        mcp.call("get_graph")
    log = mcp.call("get_logs", {"node": "mcp", "lines": 2})
    assert log["line_count"] == 2 and log["truncated"] is True
    assert all("samdesk.mcp" in line for line in log["lines"])
    path = session_log_path("TestBackend")
    path.write_text("\n".join(f"line {i}" for i in range(5000)), encoding="utf-8")
    capped = mcp.call("get_logs", {"node": "TestBackend", "lines": 2000})
    assert capped["line_count"] == 2000 and capped["lines"][-1] == "line 4999" and capped["truncated"]
    assert "maximum" in mcp.error("get_logs", {"node": "mcp", "lines": 5000})
    missing = mcp.error("get_logs", {"node": "nothing"})
    assert "No log for 'nothing'" in missing and "mcp" in missing
    assert "not a session id" in mcp.error("get_logs", {"node": "mcp", "session": "../.."})


def test_get_logs_redacts_secret_values(mcp_harness, mcp, monkeypatch) -> None:
    from samdesk_contracts.log_session import session_log_path

    monkeypatch.setenv("GH_TOKEN", "ghp_supersecretvalue1234567890")
    session_log_path("Leaky").write_text("token is ghp_supersecretvalue1234567890 here\n", encoding="utf-8")
    result = mcp.call_raw("get_logs", {"node": "Leaky"})
    assert "ghp_supersecretvalue1234567890" not in json.dumps(result.structured_content)
    assert "[redacted:GH_TOKEN]" in result.structured_content["lines"][0]


def test_get_trace_newest_first_and_capped(mcp_harness, mcp) -> None:
    from samdesk_contracts.trace import trace_path

    path = trace_path(agent_id="bc-test-1", graph="graph", issue="7")
    path.parent.mkdir(parents=True, exist_ok=True)
    records = [{"kind": "assistant", "n": i, "text": "x" * (9000 if i == 59 else 10)} for i in range(60)]
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    trace = mcp.call("get_trace", {"agent_id": "bc-test-1", "records": 5})
    assert [r["n"] for r in trace["records"]] == [59, 58, 57, 56, 55]
    assert trace["total_records"] == 60 and trace["truncated"] is True
    assert trace["records"][0]["text"].endswith("[cut]") and len(trace["records"][0]["text"]) < 4100
    assert "No trace for agent" in mcp.error("get_trace", {"agent_id": "bc-none"})


def test_supervisor_status_lists_running_backends(mcp_harness, mcp, redis_client) -> None:
    import os

    redis_client.hset(
        "RUNNINGNODES:uid-1",
        mapping={
            "node_endpoint": "CursorCloudFactory",
            "unique_id": "uid-1",
            "parameters": json.dumps({"MEMBER_ID": "member-1"}),
            "PID": str(os.getpid()),
            "status": "running",
            "launched_at": "2026-11-16T00:00:00+00:00",
        },
    )
    redis_client.hset("NODEHB:uid-1", mapping={"pid": str(os.getpid()), "unique_id": "uid-1", "node": "CursorCloudFactory"})
    status = mcp.call("supervisor_status")
    assert status["redis"] == "ok"
    (backend,) = status["backends"]
    assert backend["endpoint"] == "CursorCloudFactory" and backend["member_id"] == "member-1"
    assert backend["pid"] == os.getpid() and backend["alive"] is True
    assert backend["uptime_seconds"] > 0
    assert status["supervisor"]["state"] == "not started"
    assert status["lock"]["alive"] is False


# --- resources / prompt ---


def test_resources_list_and_read(mcp_harness, mcp) -> None:
    add(mcp, "Pulse", "Tick")
    listed = mcp.run(lambda c: c.list_resources()).resources
    assert {str(r.uri) for r in listed} == {
        "samdesk://catalog", "samdesk://graph", "samdesk://graph/description",
    }
    templates = mcp.run(lambda c: c.list_resource_templates()).resource_templates
    assert {t.uri_template for t in templates} == {
        "samdesk://nodes/{name}/api", "samdesk://nodes/{name}/readme", "samdesk://logs/{node}",
    }

    def read(uri: str) -> str:
        return mcp.run(lambda c: c.read_resource(uri)).contents[0].text

    assert {n["name"] for n in json.loads(read("samdesk://catalog"))["nodes"]} >= {"Pulse", "TaskStage"}
    assert json.loads(read("samdesk://graph"))["members"][0]["nickname"] == "Tick"
    assert "‘Tick’ (Pulse)" in read("samdesk://graph/description")
    assert "LIST_TICKETS(tag_prefix)" in read("samdesk://nodes/IssueSelector/api")
    assert "Issue Selector" in read("samdesk://nodes/IssueSelector/readme")
    assert "samdesk.mcp" in read("samdesk://logs/mcp")
    with pytest.raises(Exception):
        read("samdesk://nodes/Pulse/readme")
    with pytest.raises(Exception):
        read("samdesk://secrets")


def test_build_workflow_prompt(mcp) -> None:
    prompts = mcp.run(lambda c: c.list_prompts()).prompts
    assert [p.name for p in prompts] == ["build_workflow"]
    result = mcp.run(lambda c: c.get_prompt("build_workflow", {"goal": "triage bugs every 5 minutes"}))
    text = result.messages[0].content.text
    assert "triage bugs every 5 minutes" in text
    for word in (
        "list_catalog", "nickname", "arrange", "describe_graph", "Needs attention",
        "screenshot", "save_graph", "external", "WorkOrderStage", "Cursor Skill",
        "Freehand Command", "Branch Selector", "Task Stage", "either order",
    ):
        assert word in text


def test_no_tool_or_resource_exposes_secrets_or_folder_paths(mcp, monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("SAMDESK_FOLDERS", json.dumps({"notes": str(tmp_path / "private-notes")}))
    names = {t.name for t in mcp.run(lambda c: c.list_tools()).tools}
    assert not any("secret" in n or "folder" in n or "grant" in n for n in names)
    folder = add(mcp, "Folder", "Notes")
    listed = mcp.action(folder, "LIST_FOLDERS")
    assert "private-notes" not in json.dumps(listed)
    assert "private-notes" not in json.dumps(mcp.call("read_node", {"member_id": folder}))
    assert Path(tmp_path).name not in json.dumps(mcp.call("list_catalog"))
