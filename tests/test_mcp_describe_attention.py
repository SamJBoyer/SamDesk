"""``describe_graph``'s "Needs attention" lists faults only (#463)."""

from __future__ import annotations

from samdesk_engine.mcp.describe import describe


def _graph(status: str, tone: str) -> dict:
    member = {
        "member_id": "m1",
        "node": "MergeResolver",
        "nickname": "Merge conflicts",
        "position": [0, 0],
        "size": [100, 100],
        "parameters": {},
        "status": status,
        "tone": tone,
        "error": "",
        "hosted": True,
        "backend": {"state": "none"},
        "pins": [],
        "summary": "",
    }
    return {"members": [member], "cables": [], "not_installed": []}


def test_open_conflicts_are_not_in_needs_attention() -> None:
    described = describe(_graph("Connected · 1 conflict", "warning"))
    assert described["needs_attention"] == []
    assert described["text"].rstrip().endswith("Needs attention: nothing.")


def test_a_fault_is_in_needs_attention() -> None:
    described = describe(_graph("GitHub unreachable", "failure"))
    assert len(described["needs_attention"]) == 1
    assert "GitHub unreachable" in described["needs_attention"][0]
