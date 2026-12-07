"""The MCP viewer exposes the pins and action catalog of its running graph."""

from __future__ import annotations

import pytest

from samdesk_contracts import discover_frontends

pytestmark = pytest.mark.canvas
SPECS = discover_frontends()
NODES = sorted(SPECS)


@pytest.mark.parametrize("name", NODES)
def test_declared_pins_are_the_pins_in_the_runner_view(name: str, mcp, redis_client) -> None:
    member_id = mcp.add_and_wait(name, f"{name} under test")
    # ``read_node`` has no pins; ``get_graph`` lists each member's live pins.
    # It reads the board, which draws the runner's state a frame or two late.
    found: dict = {}

    def drawn() -> bool:
        for m in mcp.call("get_graph")["members"]:
            if m["member_id"] == member_id and (m["pins"] or not SPECS[name].pins):
                found.update(m)
                return True
        return False

    mcp.harness.wait_until(drawn, message=f"get_graph to list the pins of {name}")
    live = found["pins"]
    assert {(p["name"], p["kind"], p["role"]) for p in live} == {
        (p.name, p.kind, p.role) for p in SPECS[name].pins
    }
    assert {p["name"] for p in live if p["required"]} == {
        p.name for p in SPECS[name].pins if p.required
    }


@pytest.mark.parametrize("name", NODES)
def test_action_catalog_matches_the_running_runner_model(name: str, mcp, redis_client) -> None:
    member_id = mcp.add_and_wait(name, f"{name} under test")
    listed = mcp.call("list_actions", {"member_id": member_id})["actions"]
    assert [a["name"] for a in listed] == [a.name for a in SPECS[name].actions]
