"""How MCP reads what a model publishes (``NodeModel.state()``): status line, lamps, lists.

Pure functions; the runner client and the tools are covered by ``test_mcp_tools``.
"""

from __future__ import annotations

from samdesk_engine.mcp.describe import describe
from samdesk_engine.mcp.workspace import state_lamps, state_lists, status_line


def test_the_status_line_is_the_published_status_with_its_tone() -> None:
    assert status_line({"status": "Connected · 2 agent-ready issues", "tone": "success"}) == (
        "Connected · 2 agent-ready issues",
        "success",
    )


def test_machine_words_imply_a_tone_and_a_fault_is_a_failure() -> None:
    assert status_line({"status": "reachable"}) == ("reachable", "success")
    assert status_line({"status": "unreachable"}) == ("unreachable", "failure")
    assert status_line({"status": "checking"}) == ("checking", "pending")
    assert status_line({"status": "idle"}) == ("idle", "muted")
    assert status_line({"fault": "no model cabled", "note": "n"}) == ("no model cabled", "failure")
    assert status_line({"note": "holding an order"}) == ("holding an order", "muted")


def test_a_state_without_a_status_has_no_status_line() -> None:
    assert status_line({"count": 3}) == ("", "muted")
    assert status_line({}) == ("", "muted")
    assert status_line({"status": "  "}) == ("", "muted")


def test_lamps_follow_the_tone_and_the_connection_phase() -> None:
    lamps = state_lamps({"status": "x", "tone": "warning", "conn": "connecting"})
    assert lamps == [
        {"name": "status", "state": "warning"},
        {"name": "connection", "state": "pending"},
    ]
    assert state_lamps({"status": "x", "tone": "muted"}) == [{"name": "status", "state": "off"}]
    assert state_lamps({"conn": "error"}) == [{"name": "connection", "state": "failure"}]
    assert state_lamps({"count": 1}) == []


def test_lists_are_the_records_a_state_holds() -> None:
    lists, cut = state_lists(
        {
            "rows": [{"id": "41", "label": "Crash", "extra": 1}, {"id": "42", "title": "Typo"}],
            "short_list": ["a", "b"],
            "queued": [],
            "running": [{"order_id": "o1"}],
        }
    )
    assert cut is False
    assert lists == [
        {"name": "rows", "rows": [{"text": "Crash", "id": "41"}, {"text": "Typo", "id": "42"}]},
        {"name": "running", "rows": [{"text": "o1", "id": "o1"}]},
    ]
    many, cut = state_lists({"rows": [{"id": str(i)} for i in range(80)]})
    assert cut is True and len(many[0]["rows"]) == 50


def test_needs_attention_flags_a_failure_tone_or_a_member_error() -> None:
    def graph(**member) -> dict:
        base = {
            "member_id": "m1", "node": "GhAccessNode", "nickname": "Repo", "position": [0, 0],
            "size": [1, 1], "parameters": {}, "status": "", "tone": "muted", "error": "",
            "model": "ok", "backend": {"state": "none"}, "pins": [], "summary": "",
        }
        return {"graph": "g", "members": [{**base, **member}], "cables": [], "not_installed": []}

    assert describe(graph())["needs_attention"] == []
    assert describe(graph(status="unreachable", tone="failure"))["needs_attention"] == [
        "‘Repo’ (GhAccessNode) reports an error: unreachable"
    ]
    assert "reports an error: boom" in describe(graph(error="boom"))["needs_attention"][0]
    assert "no model" in describe(graph(model="no_model"))["needs_attention"][0]
    assert describe(graph())["text"].startswith("Graph ‘g’: 1 node, 0 cables.")
