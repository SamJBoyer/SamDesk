"""The Engine's MCP server, end to end: a real canvas, the real SDK client.

Foundation checks: it starts with the Engine on a free port, answers the SDK
client over Streamable HTTP, lists the catalog and the open graph, refuses
non-loopback callers, writes its audit log, and never touches Dear PyGui off
the frame thread.
"""

from __future__ import annotations

import socket
import urllib.error
import urllib.request

import pytest

from mcp_harness import guard_frame_thread, text_of

pytestmark = pytest.mark.canvas

CATALOG = {
    "ClaudeCodeFactory",
    "CursorCloudFactory",
    "CursorRemoteFactory",
    "CursorSkill",
    "Folder",
    "FreehandCommand",
    "GhAccessNode",
    "IssueBuilder",
    "MergeResolver",
    "Model",
    "PRNumber",
    "Pulse",
    "StickyNote",
    "BranchSelector",
    "Switch",
    "IssueSelector",
    "VisionBoard",
    "Webhook",
    "TaskStage",
    "WorkOrderStage",
}


def _post(url: str, headers: dict[str, str]) -> int:
    body = b'{"jsonrpc":"2.0","id":1,"method":"ping"}'
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **headers,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def test_server_starts_with_the_engine_and_lists_tools(mcp_harness, mcp) -> None:
    service = mcp_harness.engine.mcp
    assert service is not None and service.state == "running"
    assert service.port and service.url.endswith("/mcp")
    tools = mcp.run(lambda c: c.list_tools()).tools
    names = {tool.name for tool in tools}
    assert {"list_catalog", "get_graph", "describe_graph", "add_node", "screenshot", "close_graph"} <= names
    for tool in tools:
        assert tool.description and tool.input_schema and tool.output_schema
        assert tool.annotations is not None
    hints = {tool.name: tool.annotations for tool in tools}
    assert hints["get_graph"].read_only_hint is True
    assert hints["remove_node"].destructive_hint is True
    assert hints["call_action"].open_world_hint is True


def test_list_catalog_names_every_node(mcp) -> None:
    result = mcp.call_raw("list_catalog")
    assert not result.is_error
    assert "nodes" in text_of(result)
    nodes = {node["name"]: node for node in result.structured_content["nodes"]}
    assert set(nodes) == CATALOG
    factory = nodes["CursorCloudFactory"]
    assert factory["has_backend"] is True
    assert nodes["Pulse"]["has_backend"] is False
    assert {p["name"] for p in nodes["IssueSelector"]["parameters"]} == {
        "ISSUE_LABEL",
        "MAX_DEPTH",
        "MUX",
    }
    assert nodes["IssueSelector"]["parameters"][0]["description"]


def test_claude_code_factory_is_exposed_to_the_catalog_and_its_actions(mcp) -> None:
    """ClaudeCodeFactory (#557): in list_catalog, with its actions and their flags."""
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


def test_get_graph_reads_the_runners_published_graph(mcp_harness, mcp) -> None:
    empty = mcp.call("get_graph")
    assert empty["members"] == [] and empty["cables"] == []
    assert empty["name"] == "graph" and empty["graph"] == "graph" and empty["status"] == "running"
    assert empty["rev"] == 0

    # What a person drops on the canvas is a design command; MCP reads it from the runner.
    pulse = mcp_harness.drop("Pulse")
    graph = mcp.call("get_graph")
    assert graph["rev"] >= 1
    (member,) = graph["members"]
    assert member["member_id"] == pulse.member_id
    assert member["node"] == "Pulse" and member["nickname"] == "Pulse"
    assert member["backend"]["state"] == "none"
    assert {(p["name"], p["role"], p["kind"]) for p in member["pins"]} == {
        ("when", "in", "when"),
        ("when", "out", "when"),
    }


def test_non_loopback_host_and_browser_origin_are_refused(mcp_harness) -> None:
    url = mcp_harness.engine.mcp.url
    assert _post(url, {"Host": "evil.example.com"}) == 421
    assert _post(url, {"Origin": "https://evil.example.com"}) == 403
    # The same request from loopback names is not refused for its headers.
    assert _post(url, {}) not in (403, 421)
    assert _post(url, {"Origin": "http://localhost:3000"}) not in (403, 421)
    assert _post(url.replace("127.0.0.1", "localhost"), {}) not in (403, 421)


def test_every_call_lands_in_the_audit_log(mcp_harness, mcp) -> None:
    from samdesk_contracts.log_session import session_log_path

    mcp.call("get_graph")
    assert "Unknown tool" in mcp.error("no_such_tool")
    text = session_log_path("mcp").read_text(encoding="utf-8")
    assert 'call get_graph args={"graph": "graph"} -> ok' in text
    assert "call no_such_tool" in text and "-> error" in text


def test_tools_touch_dear_pygui_on_the_frame_thread_only(mcp_harness, mcp, monkeypatch) -> None:
    violations = guard_frame_thread(monkeypatch)
    mcp_harness.drop("IssueSelector")
    mcp.call("list_catalog")
    graph = mcp.call("get_graph")
    mcp.call("describe_graph")
    mcp.call("read_node", {"member_id": graph["members"][0]["member_id"]})
    mcp.call_raw("screenshot", {"target": "viewport"})
    assert violations == []

    # Past the one-time catalog build, only screenshot needs the frame at all.
    engine = mcp_harness.engine
    real = engine.call_on_frame
    frames: list = []

    def counted(fn, *args, **kwargs):
        frames.append(getattr(fn, "__name__", str(fn)))
        return real(fn, *args, **kwargs)

    monkeypatch.setattr(engine, "call_on_frame", counted)
    pulse = mcp.add("Pulse", "Tick")
    stage = mcp.add("TaskStage", "Stage")
    mcp.call("connect", {"src_member_id": pulse, "src_pin": "when", "dst_member_id": stage, "dst_pin": "when"})
    mcp.call("rename_node", {"member_id": pulse, "nickname": "Every 5 min"})
    mcp.call("set_parameters", {"member_id": pulse, "parameters": {"TIMER_SEC": "9"}})
    mcp.call("arrange")
    mcp.call("describe_graph")
    mcp.call("read_node", {"member_id": pulse})
    mcp.call("wait", {"member_id": pulse, "text_contains": "pulses", "seconds": 2})
    mcp.call("list_graphs")
    mcp.call("save_graph")
    mcp.call("disconnect", {"src_member_id": pulse, "src_pin": "when", "dst_member_id": stage, "dst_pin": "when"})
    mcp.call("remove_node", {"member_id": stage})
    assert frames == []
    mcp.call_raw("screenshot", {"target": "viewport"})
    assert frames, "screenshot is the one tool that reads the canvas"
    assert violations == []

    # The guard itself works: a Dear PyGui call from another thread is caught.
    import threading

    import dearpygui.dearpygui as dpg

    worker = threading.Thread(target=lambda: dpg.does_item_exist("nothing"), name="offender")
    worker.start()
    worker.join()
    assert violations == [("does_item_exist", "offender")]


def test_a_taken_port_logs_one_line_and_the_engine_runs_without_mcp(tmp_path, caplog) -> None:
    from samdesk_canvas.board.graph_model import GraphModel
    from samdesk_canvas.board.samdesk_registry import discover_samdesk_frontends
    from samdesk_canvas.main import make_engine

    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port = blocker.getsockname()[1]
    discover_samdesk_frontends()
    model = GraphModel(tmp_path / "graph.json")
    model.load()
    engine = make_engine(
        model, viewport_pos=(0, 0), supervisor_panel=False, start_mcp=True, mcp_port=port
    )
    try:
        with caplog.at_level("WARNING", logger="samdesk.engine"):
            engine.boot()
        assert engine.mcp is None
        lines = [r.getMessage() for r in caplog.records if "MCP server not started" in r.getMessage()]
        assert len(lines) == 1 and str(port) in lines[0]
        assert engine.step() is True
    finally:
        engine.shutdown()
        blocker.close()


def test_samdesk_mcp_0_disables_the_server(tmp_path, monkeypatch) -> None:
    from samdesk_canvas.board.graph_model import GraphModel
    from samdesk_canvas.main import make_engine

    monkeypatch.setenv("SAMDESK_MCP", "0")
    model = GraphModel(tmp_path / "graph.json")
    engine = make_engine(model, supervisor_panel=False, start_mcp=True, mcp_port=0)
    try:
        engine.start_services()
        assert engine.mcp is None
    finally:
        engine.stop_services()
