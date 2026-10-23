"""JSON cables carry one object. Each sink reads its own dotted path."""

from __future__ import annotations

from samdesk_contracts.cables import kinds_compatible, lookup_json_path, pin_meta


def _pin(node: str, role: str, kind: str) -> dict[str, str]:
    return pin_meta(node=node, name=kind, role=role, kind=kind)


def test_json_pins_only_patch_json() -> None:
    src = _pin("git_webhook", "out", "json")
    dst = _pin("later", "in", "json")
    assert kinds_compatible(src, dst) is True
    for kind in ("signal", "gate", "wildcard", "poll", "work", "git", "color", "folder", "model"):
        assert kinds_compatible(src, _pin("other", "in", kind)) is False
        assert kinds_compatible(_pin("other", "out", kind), dst) is False


def test_lookup_keeps_the_json_type_and_skips_a_blank_or_missing_path() -> None:
    payload = {
        "event": "pull_request",
        "body": {
            "action": "closed",
            "number": 343,
            "pull_request": {
                "title": "Show deliveries",
                "merged": False,
                "labels": [{"name": "agent-ready"}],
                "empty": None,
            },
        },
    }
    assert lookup_json_path(payload, "") == (False, None)
    assert lookup_json_path(payload, "   ") == (False, None)
    assert lookup_json_path(payload, "body..action") == (False, None)
    assert lookup_json_path(payload, "body.missing") == (False, None)
    assert lookup_json_path(payload, "body.action") == (True, "closed")
    assert lookup_json_path(payload, " body.pull_request.title ") == (True, "Show deliveries")
    found, number = lookup_json_path(payload, "body.number")
    assert found is True and number == 343 and isinstance(number, int)
    found, merged = lookup_json_path(payload, "body.pull_request.merged")
    assert found is True and merged is False
    found, pull = lookup_json_path(payload, "body.pull_request")
    assert found is True and pull is payload["body"]["pull_request"]
    found, labels = lookup_json_path(payload, "body.pull_request.labels")
    assert found is True and labels == [{"name": "agent-ready"}]
    assert lookup_json_path(payload, "body.pull_request.labels.0") == (False, None)
    assert lookup_json_path(payload, "body.pull_request.labels.0.name") == (False, None)
    assert lookup_json_path(payload, "body.pull_request.empty") == (True, None)
    assert lookup_json_path({"a": {"0": 1}}, "a.0") == (True, 1)


def test_emit_hands_each_sink_its_own_field_from_the_same_payload() -> None:
    from engine.cables import CableGraph, Link

    graph = CableGraph()
    src = "samdesk::src::json.out"
    action = "samdesk::a::json.in"
    merged = "samdesk::b::json.in"
    labels = "samdesk::c::json.in"
    blank = "samdesk::d::json.in"
    missing = "samdesk::e::json.in"
    indexed = "samdesk::f::json.in"
    ends = {
        1: action,
        2: merged,
        3: labels,
        4: blank,
        5: missing,
        6: indexed,
    }
    graph.outgoing[src] = list(ends)
    for item, dst in ends.items():
        graph.links[item] = Link(
            item=item,
            src=src,
            dst=dst,
            kind="json",
            theme=0,
            color_item=0,
            hover_item=0,
        )
    graph.set_json_path(action, "body.action")
    graph.set_json_path(merged, "body.pull_request.merged")
    graph.set_json_path(labels, "body.pull_request.labels")
    graph.set_json_path(blank, "  ")
    graph.set_json_path(missing, "body.nope")
    graph.set_json_path(indexed, "body.pull_request.labels.0")
    got: dict[str, object] = {}
    for pin in ends.values():
        graph.bind_json(pin, lambda value, pin=pin: got.__setitem__(pin, value))

    payload = {
        "event": "pull_request",
        "delivery": "d1",
        "body": {
            "action": "closed",
            "pull_request": {"merged": True, "labels": ["bug"]},
        },
    }
    graph.emit_json(src, payload)
    assert graph.values[src] is payload
    assert got[action] == "closed"
    assert got[merged] is True
    assert got[labels] is payload["body"]["pull_request"]["labels"]
    assert blank not in got
    assert missing not in got
    assert indexed not in got
