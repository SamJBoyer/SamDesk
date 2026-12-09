"""Every MCP tool, resource, and the prompt, through the real SDK client.

The tools talk to graph runners over Redis, by graph name: the ``mcp``
client acts on the harness's graph (``graph``) unless a test names another.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mcp_harness import images_of, text_of

pytestmark = pytest.mark.canvas

REPO = "https://github.com/acme/widgets"


def add(mcp, node: str, nickname: str, **extra) -> str:
    return mcp.add(node, nickname, **extra)


def member(mcp, member_id: str, graph: str = "graph") -> dict:
    return next(m for m in mcp.call("get_graph", {"graph": graph})["members"] if m["member_id"] == member_id)


def rect(m: dict) -> tuple[float, float, float, float]:
    x, y = m["position"]
    w, h = m["size"]
    return x, y, x + w, y + h


def overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def saved(tmp_path: Path, graph: str = "graph") -> dict:
    return json.loads((tmp_path / "graphs" / f"{graph}.json").read_text(encoding="utf-8"))


# --- addressing ---


def test_every_graph_tool_requires_a_graph_and_names_the_one_it_acted_on(mcp) -> None:
    tools = mcp.run(lambda c: c.list_tools()).tools
    graph_scoped = {t.name for t in tools if "graph" in t.input_schema["properties"]}
    assert graph_scoped == {
        "get_graph", "describe_graph", "add_node", "remove_node", "connect", "disconnect",
        "set_parameters", "rename_node", "list_actions", "call_action", "read_node", "arrange",
        "wait", "screenshot", "open_graph", "new_graph", "close_graph", "save_graph",
    }
    for tool in tools:
        if tool.name in graph_scoped:
            assert "graph" in tool.input_schema["required"], tool.name
    message = text_of(mcp.call_bare("get_graph", {}))
    assert "Bad arguments for get_graph" in message and "graph" in message

    pulse = add(mcp, "Pulse", "Tick")
    for name, args in (
        ("get_graph", {}),
        ("describe_graph", {}),
        ("read_node", {"member_id": pulse}),
        ("list_actions", {"member_id": pulse}),
        ("arrange", {}),
        ("rename_node", {"member_id": pulse, "nickname": "Tock"}),
        ("save_graph", {}),
    ):
        assert mcp.call(name, args)["graph"] == "graph", name


def test_an_unknown_or_stopped_graph_is_refused_with_the_running_graphs(mcp, mcp_harness, runner_stack) -> None:
    pulse = add(mcp, "Pulse", "Tick")
    runner_stack.start("second")
    for tool, args in (
        ("get_graph", {}),
        ("describe_graph", {}),
        ("add_node", {"node": "Pulse", "nickname": "x"}),
        ("remove_node", {"member_id": pulse}),
        ("read_node", {"member_id": pulse}),
        ("call_action", {"member_id": pulse, "action": "PULSE"}),
        ("arrange", {}),
        ("save_graph", {}),
        ("wait", {"member_id": pulse, "status_contains": "x", "seconds": 0}),
    ):
        message = mcp.error(tool, {**args, "graph": "nowhere"})
        assert "No graph runner is running for 'nowhere'" in message, (tool, message)
        assert "graph" in message and "second" in message, (tool, message)
    assert "bad graph name" in mcp.error("get_graph", {"graph": "a:b"})
    # A graph with a file but no runner is refused the same way, naming what runs.
    runner_stack.write("sleeping")
    message = mcp.error("get_graph", {"graph": "sleeping"})
    assert "'sleeping'" in message and "open_graph" in message


def test_two_graphs_are_independent(mcp, runner_stack) -> None:
    runner_stack.start("other")
    here = add(mcp, "Pulse", "Here")
    there = mcp.call("add_node", {"graph": "other", "node": "Pulse", "nickname": "There"})
    assert there["graph"] == "other"
    assert [m["nickname"] for m in mcp.call("get_graph", {"graph": "graph"})["members"]] == ["Here"]
    assert [m["nickname"] for m in mcp.call("get_graph", {"graph": "other"})["members"]] == ["There"]
    assert "No member with id" in mcp.error("remove_node", {"graph": "other", "member_id": here})


# --- add / remove / rename ---


def test_add_node_labels_places_and_runs(mcp_harness, mcp, tmp_path) -> None:
    added = mcp.call("add_node", {"node": "Pulse", "nickname": "Every 5 min"})
    member_id = added["member_id"]
    assert added["graph"] == "graph" and added["member_status"] == "ok"
    assert member(mcp, member_id)["nickname"] == "Every 5 min"
    # A design command writes the graph file before it replies.
    assert saved(tmp_path)["members"][member_id]["nickname"] == "Every 5 min"
    assert mcp.call("get_graph")["rev"] >= 1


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


def test_auto_placement_never_overlaps_and_follows_the_flow(mcp) -> None:
    gh = add(mcp, "GhAccessNode", "Repo")
    dispatcher = add(mcp, "IssueSelector", "Bug intake")
    stage = add(mcp, "TaskStage", "Stage")
    other = add(mcp, "Pulse", "Tick")
    again = add(mcp, "Pulse", "Tock")
    members = {m["member_id"]: m for m in mcp.call("get_graph")["members"]}
    ids = [gh, dispatcher, stage, other, again]
    for i, a in enumerate(ids):
        for b in ids[i + 1 :]:
            assert not overlap(rect(members[a]), rect(members[b])), (members[a], members[b])
    # A node lands to the right of the one that can feed it.
    assert members[dispatcher]["position"][0] > members[gh]["position"][0]
    assert members[stage]["position"][0] > members[dispatcher]["position"][0]


def test_remove_node_stops_the_member_and_cuts_its_cables(mcp) -> None:
    pulse = add(mcp, "Pulse", "Tick")
    stage = add(mcp, "TaskStage", "Stage")
    mcp.call("connect", {"src_member_id": pulse, "src_pin": "when", "dst_member_id": stage, "dst_pin": "when"})
    result = mcp.call_raw("remove_node", {"member_id": pulse})
    assert text_of(result) == "removed Pulse ‘Tick’ from graph"
    graph = mcp.call("get_graph")
    assert [m["member_id"] for m in graph["members"]] == [stage]
    assert graph["cables"] == []
    message = mcp.error("remove_node", {"member_id": pulse})
    assert "No member with id" in message and "‘Stage’ (TaskStage)" in message


def test_rename_persists_after_save_graph(mcp, tmp_path) -> None:
    pulse = add(mcp, "Pulse", "Tick")
    result = mcp.call_raw("rename_node", {"member_id": pulse, "nickname": "  Every   5 min "})
    assert "‘Tick’ to ‘Every 5 min’" in text_of(result)
    assert result.structured_content["previous"] == "Tick" and result.structured_content["graph"] == "graph"
    assert member(mcp, pulse)["nickname"] == "Every 5 min"
    mcp.call("save_graph")
    assert saved(tmp_path)["members"][pulse]["nickname"] == "Every 5 min"
    assert "nickname must not be blank" in mcp.error("rename_node", {"member_id": pulse, "nickname": "  "})
    assert "No member with id" in mcp.error("rename_node", {"member_id": "nope", "nickname": "x"})


# --- cables ---


def test_connect_validates_pins_and_kinds(mcp) -> None:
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
    assert len(mcp.call("get_graph")["cables"]) == 1


def test_disconnect_cuts_one_cable(mcp) -> None:
    pulse = add(mcp, "Pulse", "Tick")
    stage = add(mcp, "TaskStage", "Stage")
    ends = {"src_member_id": pulse, "src_pin": "when", "dst_member_id": stage, "dst_pin": "when"}
    mcp.call("connect", ends)
    assert text_of(mcp.call_raw("disconnect", ends)).startswith("cut ")
    assert mcp.call("get_graph")["cables"] == []
    assert "There is no cable" in mcp.error("disconnect", ends)


# --- parameters ---


def test_set_parameters_merges_and_keeps_cables(mcp) -> None:
    pulse = add(mcp, "Pulse", "Tick")
    stage = add(mcp, "TaskStage", "Stage")
    mcp.call("connect", {"src_member_id": pulse, "src_pin": "when", "dst_member_id": stage, "dst_pin": "when"})
    result = mcp.call("set_parameters", {"member_id": pulse, "parameters": {"TIMER_SEC": "12"}})
    assert result["changed"] == ["TIMER_SEC"] and result["graph"] == "graph"
    assert float(result["parameters"]["TIMER_SEC"]) == 12.0
    m = member(mcp, pulse)
    assert float(m["parameters"]["TIMER_SEC"]) == 12.0
    assert m["nickname"] == "Tick" and m["model"] == "ok"
    assert len(mcp.call("get_graph")["cables"]) == 1
    message = mcp.error("set_parameters", {"member_id": pulse, "parameters": {"NOPE": "1"}})
    assert "no parameter 'NOPE'" in message and "TIMER_SEC, TIMER_ON" in message


def test_pulse_takes_minutes_and_reports_a_clamp(mcp, tmp_path) -> None:
    added = mcp.call("add_node", {"node": "Pulse", "nickname": "Slow", "parameters": {"TIMER_SEC": 300}})
    assert float(added["parameters"]["TIMER_SEC"]) == 300.0 and added["adjusted"] == {}
    pulse = added["member_id"]
    result = mcp.call("set_parameters", {"member_id": pulse, "parameters": {"TIMER_SEC": 5000}})
    assert result["parameters"]["TIMER_SEC"] == "3600.0"
    assert result["adjusted"] == {"TIMER_SEC": {"requested": "5000", "effective": "3600.0"}}
    assert "Adjusted by the node" in text_of(mcp.call_raw("set_parameters", {"member_id": pulse, "parameters": {"TIMER_SEC": 7000}}))
    assert saved(tmp_path)["members"][pulse]["parameters"]["TIMER_SEC"] == "3600.0"
    # Asking for what the node keeps is not an adjustment, even as 300 against 300.0.
    kept = mcp.call("set_parameters", {"member_id": pulse, "parameters": {"TIMER_SEC": "300"}})
    assert kept["adjusted"] == {}
    clamped = mcp.call("add_node", {"node": "Pulse", "nickname": "Fast", "parameters": {"TIMER_SEC": 5000}})
    assert clamped["parameters"]["TIMER_SEC"] == "3600.0"
    assert clamped["adjusted"]["TIMER_SEC"] == {"requested": "5000", "effective": "3600.0"}
    assert member(mcp, clamped["member_id"])["parameters"]["TIMER_SEC"] == "3600.0"


# --- actions ---


def test_list_actions_and_call_action(mcp) -> None:
    model = add(mcp, "Model", "Coder")
    listed = mcp.call("list_actions", {"member_id": model})
    by_name = {a["name"]: a for a in listed["actions"]}
    assert set(by_name) == {"LIST_MODELS", "SHORT_LIST", "SELECT_MODEL", "USE_MODEL"}
    assert by_name["LIST_MODELS"]["read_only"] is True
    assert by_name["SELECT_MODEL"]["input_schema"]["required"] == ["model"]

    assert mcp.action(model, "SELECT_MODEL", {"model": "grok-4.7 effort=xhigh"}) is True
    assert mcp.action(model, "USE_MODEL", {"model": "grok-4.7 effort=xhigh"}) is True
    assert member(mcp, model)["parameters"].get("CHOSEN") == "grok-4.7 effort=xhigh" or mcp.call(
        "wait", {"member_id": model, "text_contains": "grok-4.7", "seconds": 5}
    )["met"]

    unknown = mcp.error("call_action", {"member_id": model, "action": "DELETE_ALL"})
    assert "no action 'DELETE_ALL'" in unknown and "LIST_MODELS, SHORT_LIST, SELECT_MODEL, USE_MODEL" in unknown
    missing = mcp.error("call_action", {"member_id": model, "action": "SELECT_MODEL"})
    assert "missing model" in missing and "model: str" in missing
    wrong = mcp.error("call_action", {"member_id": model, "action": "SELECT_MODEL", "args": {"model": 7}})
    assert "model must be str" in wrong


def test_call_action_returns_the_methods_real_value_so_list_tools_work(mcp) -> None:
    model = add(mcp, "Model", "Coder")
    assert mcp.action(model, "SHORT_LIST") == []
    mcp.action(model, "SELECT_MODEL", {"model": "grok-4.7 effort=xhigh"})
    mcp.action(model, "SELECT_MODEL", {"model": "composer-2"})
    result = mcp.call("call_action", {"member_id": model, "action": "SHORT_LIST"})
    assert result["result"] == ["grok-4.7 effort=xhigh", "composer-2"]
    assert result["read_only"] is True and result["graph"] == "graph"


# --- read_node / wait ---


def test_read_node_reports_the_published_state(mcp, fake_gh) -> None:
    pulse = add(mcp, "Pulse", "Tick", parameters={"TIMER_SEC": "30"})
    node = mcp.call("read_node", {"member_id": pulse})
    assert node["graph"] == "graph" and node["nickname"] == "Tick" and node["member_status"] == "ok"
    assert float(node["parameters"]["TIMER_SEC"]) == 30
    assert node["backend"] == {"state": "none", "endpoints": []}
    assert node["last_error"] == ""
    assert node["state"]["seconds"] == 30 and node["state"]["pulses"] == 0
    assert node["status"] == {"text": "", "tone": "muted"}


def test_wait_times_out_and_says_so(mcp) -> None:
    pulse = add(mcp, "Pulse", "Tick")
    result = mcp.call_raw("wait", {"member_id": pulse, "status_contains": "never shown", "seconds": 0.3})
    assert result.structured_content["met"] is False
    assert "timed out" in text_of(result)
    assert "needs one of" in mcp.error("wait", {"member_id": pulse})


def test_wait_status_contains_matches_the_status_line_only(mcp) -> None:
    model = add(mcp, "Model", "Coder")
    mcp.action(model, "SELECT_MODEL", {"model": "grok-4.7 effort=xhigh"})
    node = mcp.call("read_node", {"member_id": model})
    # The Model node publishes no status line; its chosen model is state elsewhere.
    assert node["status"]["text"] == "" and node["state"]["chosen"] == "grok-4.7 effort=xhigh"
    missed = mcp.call("wait", {"member_id": model, "status_contains": "grok-4.7", "seconds": 0.3})
    assert missed["met"] is False
    found = mcp.call("wait", {"member_id": model, "text_contains": "GROK-4.7", "seconds": 5})
    assert found["met"] is True


# --- arrange / screenshot ---


def test_arrange_orders_by_flow_without_overlap(mcp) -> None:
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
    mcp_harness.settle()
    whole = mcp.call_raw("screenshot", {"target": "viewport"})
    (png,) = images_of(whole)
    import dearpygui.dearpygui as dpg

    client = (dpg.get_viewport_client_width(), dpg.get_viewport_client_height())
    assert png_size(png) == client
    assert tuple(whole.structured_content["viewport"]) == client
    assert (whole.structured_content["width"], whole.structured_content["height"]) == client
    assert whole.structured_content["graph"] == "graph"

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


def test_screenshot_refuses_a_graph_the_canvas_is_not_showing(mcp_harness, mcp, runner_stack) -> None:
    runner_stack.start("elsewhere")
    message = mcp.error("screenshot", {"graph": "elsewhere", "target": "graph"})
    assert "showing graph 'graph', not 'elsewhere'" in message
    assert "does not switch the canvas view" in message
    assert mcp_harness.board.viewer.graph == "graph"
    # Any other name is refused the same way: the canvas shows another graph.
    assert "showing graph 'graph', not 'nowhere'" in mcp.error("screenshot", {"graph": "nowhere"})


# --- graph files and lifecycle ---


def test_graph_files_round_trip(mcp_harness, mcp, tmp_path) -> None:
    graphs = tmp_path / "graphs"
    listed = mcp.call("list_graphs")
    assert [(g["name"], g["running"]) for g in listed["graphs"]] == [("graph", True)]
    assert listed["running"] == ["graph"]

    created = mcp.call("new_graph", {"graph": "bug-intake"})
    assert created["name"] == "bug-intake" and created["started"] is True and (graphs / "bug-intake.json").is_file()
    assert "already exists" in mcp.error("new_graph", {"graph": "bug-intake"})
    assert "not a graph name" in mcp.error("new_graph", {"graph": "../escape"})

    on = {"graph": "bug-intake"}
    pulse = mcp.call("add_node", {**on, "node": "Pulse", "nickname": "Tick"})["member_id"]
    stage = mcp.call("add_node", {**on, "node": "TaskStage", "nickname": "Stage"})["member_id"]
    mcp.call("connect", {**on, "src_member_id": pulse, "src_pin": "when", "dst_member_id": stage, "dst_pin": "when"})
    assert mcp.call("save_graph", on)["cables"] == 1
    copied = mcp.call("save_graph", {**on, "name": "copy"})
    assert copied["copy"]["name"] == "copy" and (graphs / "copy.json").is_file()
    assert json.loads((graphs / "copy.json").read_text(encoding="utf-8")) == saved(tmp_path, "bug-intake")
    assert "already exists" in mcp.error("save_graph", {**on, "name": "graph"})
    assert mcp.call("list_graphs")["running"] == ["bug-intake", "graph"]
    # The copy is not started: it shares member ids with the original.
    assert next(g for g in mcp.call("list_graphs")["graphs"] if g["name"] == "copy")["running"] is False

    opened = mcp.call("open_graph", {"graph": "copy"})
    assert opened["started"] is True and opened["members"] == 2 and opened["cables"] == 1
    assert mcp.call("open_graph", {"graph": "copy"})["started"] is False
    reopened = mcp.call("get_graph", {"graph": "copy"})
    assert {m["nickname"] for m in reopened["members"]} == {"Tick", "Stage"}
    assert len(reopened["cables"]) == 1
    missing = mcp.error("open_graph", {"graph": "nowhere"})
    assert "no graph file" in missing.lower() and "nothing was started" in missing
    # The canvas still shows the graph it showed.
    assert mcp_harness.board.viewer.graph == "graph"
    assert {g["name"] for g in mcp.call("list_graphs")["graphs"]} == {"graph", "bug-intake", "copy"}


def test_close_graph_stops_the_runner_and_keeps_the_file(mcp, tmp_path, runner_stack) -> None:
    mcp.call("new_graph", {"graph": "temp"})
    mcp.call("add_node", {"graph": "temp", "node": "Pulse", "nickname": "Tick"})
    assert "temp" in mcp.call("list_graphs")["running"]
    closed = mcp.call("close_graph", {"graph": "temp"})
    assert closed == {"graph": "temp", "stopped": True}
    assert "temp" not in mcp.call("list_graphs")["running"]
    assert (tmp_path / "graphs" / "temp.json").is_file()
    message = mcp.error("get_graph", {"graph": "temp"})
    assert "No graph runner is running for 'temp'" in message and "graph" in message
    assert "nothing to close" in mcp.error("close_graph", {"graph": "temp"})
    # It starts again from its file, with what it held.
    again = mcp.call("open_graph", {"graph": "temp"})
    assert again["started"] is True and again["members"] == 1


def test_save_graph_as_refuses_an_existing_file_unless_overwrite(mcp, tmp_path) -> None:
    graphs = tmp_path / "graphs"
    add(mcp, "Pulse", "Tick")
    mcp.call("new_graph", {"graph": "keep"})
    kept = (graphs / "keep.json").read_bytes()
    assert "already exists" in mcp.error("save_graph", {"name": "keep"})
    assert (graphs / "keep.json").read_bytes() == kept
    mcp.call("save_graph", {"name": "keep", "overwrite": True})
    assert (graphs / "keep.json").read_bytes() != kept


def test_first_change_backs_up_the_graph_file(mcp, tmp_path) -> None:
    path = tmp_path / "graphs" / "graph.json"
    before = path.read_text(encoding="utf-8")
    mcp.call("get_graph")
    backups = tmp_path / "graphs" / ".mcp-backup"
    assert not backups.exists()
    add(mcp, "TaskStage", "Stage")
    (backup,) = list(backups.iterdir())
    assert backup.name.endswith("-graph.json") and backup.read_text(encoding="utf-8") == before
    add(mcp, "Pulse", "Tick")
    assert len(list(backups.iterdir())) == 1


# --- narration / read-only ---


def test_mutating_tools_narrate_on_the_status_strip(mcp_harness, mcp) -> None:
    import dearpygui.dearpygui as dpg

    pulse = add(mcp, "Pulse", "Tick")
    mcp.call("remove_node", {"member_id": pulse})
    mcp_harness.pump(3)
    assert "removed Pulse" in dpg.get_value("bottom_bar::status")


def test_read_only_mode_refuses_every_mutating_tool(mcp_harness, mcp, monkeypatch, tmp_path) -> None:
    pulse = add(mcp, "Pulse", "Tick")
    monkeypatch.setenv("SAMDESK_MCP_READONLY", "1")
    tools = mcp.run(lambda c: c.list_tools()).tools
    mutating = [t.name for t in tools if not t.annotations.read_only_hint]
    assert set(mutating) == {
        "add_node", "remove_node", "connect", "disconnect", "set_parameters", "rename_node",
        "call_action", "arrange", "open_graph", "new_graph", "close_graph", "save_graph",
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
        "open_graph": {"graph": "graph"},
        "new_graph": {"graph": "other"},
        "close_graph": {},
        "save_graph": {},
    }
    path = tmp_path / "graphs" / "graph.json"
    before = path.read_text(encoding="utf-8")
    for name in mutating:
        assert "read-only" in mcp.error(name, samples[name]), name
    assert [m["member_id"] for m in mcp.call("get_graph")["members"]] == [pulse]
    assert path.read_text(encoding="utf-8") == before
    assert not (tmp_path / "graphs" / "other.json").exists()
    # Reading still works, and so does a read-only action.
    assert len(mcp.call("get_graph")["members"]) == 1
    assert mcp.call("list_actions", {"member_id": pulse})["actions"]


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
    assert status["lock"]["alive"] is True
    assert [r["graph"] for r in status["runners"]] == ["graph"]


# --- resources / prompt ---


def test_resources_list_and_read(mcp) -> None:
    add(mcp, "Pulse", "Tick")
    listed = mcp.run(lambda c: c.list_resources()).resources
    assert {str(r.uri) for r in listed} == {"samdesk://catalog", "samdesk://graphs"}
    templates = mcp.run(lambda c: c.list_resource_templates()).resource_templates
    assert {t.uri_template for t in templates} == {
        "samdesk://graphs/{graph}",
        "samdesk://graphs/{graph}/description",
        "samdesk://nodes/{name}/api",
        "samdesk://nodes/{name}/readme",
        "samdesk://logs/{node}",
    }

    def read(uri: str) -> str:
        return mcp.run(lambda c: c.read_resource(uri)).contents[0].text

    assert {n["name"] for n in json.loads(read("samdesk://catalog"))["nodes"]} >= {"Pulse", "TaskStage"}
    assert json.loads(read("samdesk://graphs"))["running"] == ["graph"]
    assert json.loads(read("samdesk://graphs/graph"))["members"][0]["nickname"] == "Tick"
    assert "‘Tick’ (Pulse)" in read("samdesk://graphs/graph/description")
    assert "LIST_TICKETS(tag_prefix)" in read("samdesk://nodes/IssueSelector/api")
    assert "Issue Selector" in read("samdesk://nodes/IssueSelector/readme")
    assert "samdesk.mcp" in read("samdesk://logs/mcp")
    with pytest.raises(Exception):
        read("samdesk://graphs/nowhere")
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
    listed = mcp.call("list_actions", {"member_id": folder})
    assert "private-notes" not in json.dumps(listed)
    assert "private-notes" not in json.dumps(mcp.call("read_node", {"member_id": folder}))
    assert Path(tmp_path).name not in json.dumps(mcp.call("list_catalog"))
