"""Each node's declared actions are exactly the calls its ``API.md`` documents.

Headless. For every catalog node: the ``NodeAction`` names equal the calls in
``API.md``, every ``fn`` resolves, and every parameter name is in the Python
signature (and in the argument list ``API.md`` prints, when it prints one).
Code and docs cannot drift apart without this failing.
"""

from __future__ import annotations

import pytest

from samdesk_contracts import discover_frontends, iter_node_manifests
from samdesk_contracts.actions import (
    ActionError,
    ActionParam,
    NodeAction,
    PinSpec,
    documented_calls,
    find_action,
    signature_params,
)

NODE_DIRS = {name: directory for name, _module, directory in iter_node_manifests()}
NODES = sorted(NODE_DIRS)
PIN_KINDS = {
    "signal", "color", "gate", "work", "why", "work_order", "task", "model",
    "repo", "target", "command", "folder", "json", "when",
}


@pytest.fixture(scope="module")
def specs():
    return discover_frontends()


def test_the_catalog_is_the_installed_nodes() -> None:
    assert NODES == [
        "BranchSelector",
        "ClaudeCloudFactory",
        "CursorCloudFactory",
        "CursorRemoteFactory",
        "CursorSkill",
        "Folder",
        "FreehandCommand",
        "GhAccessNode",
        "IssueBuilder",
        "IssueSelector",
        "MergeResolver",
        "Model",
        "PRNumber",
        "Pulse",
        "StickyNote",
        "Switch",
        "TaskStage",
        "VisionBoard",
        "Webhook",
        "WorkOrderStage",
    ]


@pytest.mark.parametrize("name", NODES)
def test_actions_are_exactly_the_calls_in_api_md(name: str, specs) -> None:
    documented = documented_calls((NODE_DIRS[name] / "API.md").read_text(encoding="utf-8"))
    declared = [action.name for action in specs[name].actions]
    assert len(declared) == len(set(declared)), f"{name}: an action is declared twice"
    assert set(declared) == set(documented), (
        f"{name}: actions and API.md differ. Only in code: {sorted(set(declared) - set(documented))}; "
        f"only in API.md: {sorted(set(documented) - set(declared))}"
    )


@pytest.mark.parametrize("name", NODES)
def test_every_action_resolves_and_matches_its_signature(name: str, specs) -> None:
    documented = documented_calls((NODE_DIRS[name] / "API.md").read_text(encoding="utf-8"))
    for action in specs[name].actions:
        fn = action.resolve()
        expected = signature_params(fn)
        declared = [param.name for param in action.params]
        assert declared == expected, f"{name}.{action.name}: params {declared} != signature {expected}"
        in_docs = documented[action.name]
        if in_docs is not None:
            assert declared == in_docs, f"{name}.{action.name}: params {declared} != API.md {in_docs}"
        assert action.summary.strip(), f"{name}.{action.name} has no summary"
        for param in action.params:
            assert param.description.strip(), f"{name}.{action.name}.{param.name} has no description"


@pytest.mark.parametrize("name", NODES)
def test_every_node_has_a_summary_and_well_formed_pins(name: str, specs) -> None:
    spec = specs[name]
    summary = spec.summary.strip()
    assert summary and summary.endswith(".") and "\n" not in summary
    seen = set()
    for pin in spec.pins:
        assert pin.kind in PIN_KINDS, f"{name}: pin {pin.name} has unknown kind {pin.kind}"
        assert pin.kind != "gh" and pin.name != "gh", f"{name} still offers a gh pin"
        assert (pin.name, pin.role) not in seen, f"{name}: pin {pin.name}.{pin.role} declared twice"
        seen.add((pin.name, pin.role))


def test_documented_calls_reads_both_spellings() -> None:
    text = """<API>

LIST_TICKETS(tag_prefix) → [{id}]
Tickets. Call this (it is cheap) to get ids.

set_gh_url(tag_prefix, url)
Write the URL.

PULSE
Fire one pulse. NOTES and CONTAINERS are not calls.

No method. A packet (event, delivery) arrives.

</API>
<connections>
INPUT for WHEN -> PULSE
OTHER
</connections>
"""
    assert documented_calls(text) == {"LIST_TICKETS": [], "set_gh_url": ["url"], "PULSE": None}


# --- the contract itself ---


def _action(**kwargs) -> NodeAction:
    return NodeAction(
        name="SEND",
        fn=lambda tag_prefix, ticket_id, loud=False: (tag_prefix, ticket_id, loud),
        summary="send",
        params=(
            ActionParam("ticket_id", "str", "an id"),
            ActionParam("loud", "bool", "shout", required=False),
        ),
        **kwargs,
    )


def test_check_args_accepts_what_fits_and_explains_what_does_not() -> None:
    action = _action()
    assert action.check_args({"ticket_id": "7"}) == {"ticket_id": "7"}
    with pytest.raises(ActionError, match="missing ticket_id.*ticket_id: str, loud: bool \\(optional\\)"):
        action.check_args({})
    with pytest.raises(ActionError, match="does not take nope"):
        action.check_args({"ticket_id": "7", "nope": 1})
    with pytest.raises(ActionError, match="ticket_id must be str"):
        action.check_args({"ticket_id": 7})
    with pytest.raises(ActionError, match="loud must be bool"):
        action.check_args({"ticket_id": "7", "loud": "yes"})


def test_param_types_and_enum() -> None:
    assert ActionParam("n", "int", "d").schema()["type"] == "integer"
    assert ActionParam("xs", "list[str]", "d").schema() == {
        "type": "array",
        "items": {"type": "string"},
        "description": "d",
    }
    with pytest.raises(ValueError):
        ActionParam("x", "dict", "d")
    route = NodeAction(
        name="ROUTE",
        fn=lambda tag_prefix, way: way,
        summary="route",
        params=(ActionParam("way", "str", "which", enum=("upper", "lower")),),
    )
    assert route.input_schema()["properties"]["way"]["enum"] == ["upper", "lower"]
    with pytest.raises(ActionError, match="one of upper, lower"):
        route.check_args({"way": "sideways"})
    count = NodeAction(name="N", fn=lambda t, n, r: 0, summary="s", params=(
        ActionParam("n", "int", "d"), ActionParam("r", "float", "d")))
    assert count.check_args({"n": 2, "r": 1}) == {"n": 2, "r": 1.0}
    with pytest.raises(ActionError):
        count.check_args({"n": True, "r": 1.0})


def test_hints_and_schema() -> None:
    action = _action(external=True, destructive=True)
    assert action.hints() == {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True}
    schema = action.input_schema()
    assert schema["required"] == ["ticket_id"] and schema["additionalProperties"] is False
    with pytest.raises(ValueError):
        _action(read_only=True, external=True)
    assert find_action((action,), "send") is action
    assert find_action((action,), "other") is None
    with pytest.raises(ValueError):
        PinSpec("x", "gh", "sideways")


def test_resolve_reports_a_bad_path() -> None:
    with pytest.raises(ActionError, match="cannot import"):
        NodeAction(name="X", fn="no_such_module_anywhere.fn", summary="s").resolve()
    with pytest.raises(ActionError, match="not a function"):
        NodeAction(name="X", fn="json.no_such_function", summary="s").resolve()
    with pytest.raises(ActionError, match="dotted path"):
        NodeAction(name="X", fn="nodots", summary="s").resolve()
