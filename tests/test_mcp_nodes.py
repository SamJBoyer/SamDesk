"""MCP exposes the pins, action catalog and published state of every catalog node."""

from __future__ import annotations

import pytest

from samdesk_contracts import discover_frontends

pytestmark = pytest.mark.canvas
SPECS = discover_frontends()
NODES = sorted(SPECS)


@pytest.mark.parametrize("name", NODES)
def test_declared_pins_are_the_pins_in_the_graph(name: str, mcp) -> None:
    member_id = mcp.add(name, f"{name} under test")
    (found,) = [m for m in mcp.call("get_graph")["members"] if m["member_id"] == member_id]
    assert {(p["name"], p["kind"], p["role"]) for p in found["pins"]} == {
        (p.name, p.kind, p.role) for p in SPECS[name].pins
    }
    assert {p["name"] for p in found["pins"] if p["required"]} == {
        p.name for p in SPECS[name].pins if p.required
    }


@pytest.mark.parametrize("name", NODES)
def test_action_catalog_matches_the_running_runner_model(name: str, mcp) -> None:
    member_id = mcp.add(name, f"{name} under test")
    listed = mcp.call("list_actions", {"member_id": member_id})["actions"]
    assert [a["name"] for a in listed] == [a.name for a in SPECS[name].actions]


@pytest.mark.parametrize("name", NODES)
def test_every_node_publishes_a_state_mcp_can_read(name: str, mcp) -> None:
    member_id = mcp.add(name, f"{name} under test")
    node = mcp.call("read_node", {"member_id": member_id})
    assert node["graph"] == "graph" and node["node"] == name
    assert node["member_status"] in ("ok", "no_model"), node
    assert node["last_error"] == "" or node["member_status"] == "no_model", node
    assert isinstance(node["state"], dict) and isinstance(node["status"]["text"], str)
