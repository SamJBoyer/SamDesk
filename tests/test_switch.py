"""Switch routes one WHERE work order to the selected output."""

from __future__ import annotations

from switch_app import (
    PIN_LOWER,
    PIN_UPPER,
    TAP,
    Switch,
    clip_segment,
    intersect_rects,
    live_sinks,
    normalize_route,
    payloads_for,
    read_parameters,
    toggle,
)
from switch_app import _LIVE


def _order() -> dict[str, str]:
    return {
        "order_id": "o-1",
        "sink_id": "switch-1",
        "repo_url": "https://github.com/acme/widgets",
        "what": "https://github.com/acme/widgets",
        "why": "fix the switch",
        "who": "grok",
        "when": "now",
        "where": "switch",
        "instructions": "fix the switch",
        "title": "route",
    }


def test_route_defaults_to_the_upper_output() -> None:
    assert normalize_route(None) == PIN_UPPER
    assert normalize_route("nope") == PIN_UPPER
    assert normalize_route(" LOWER ") == PIN_LOWER
    assert Switch().route == PIN_UPPER
    assert Switch({"ROUTE": "lower"}).route == PIN_LOWER


def test_face_word_is_tap() -> None:
    assert TAP == "tap"


def test_toggle_flips_the_live_output() -> None:
    node = Switch()
    node.toggle()
    assert node.route == PIN_LOWER
    node.toggle()
    assert node.route == PIN_UPPER
    _LIVE["samdesk::s"] = node
    try:
        assert read_parameters("samdesk::s") == {"ROUTE": PIN_UPPER}
        toggle("samdesk::s")
        assert read_parameters("samdesk::s") == {"ROUTE": PIN_LOWER}
    finally:
        _LIVE.pop("samdesk::s", None)


def test_payload_keeps_the_order_and_names_the_factory() -> None:
    sinks = live_sinks(
        [
            {"sink_id": "switch-1", "graphtype": "switch"},
            {"sink_id": "factory-a", "graphtype": "cloud_factory"},
            {"sink_id": "factory-b", "graphtype": "cloud_remote"},
        ],
        member_id="switch-1",
    )
    routed = payloads_for(_order(), sinks)
    assert [sink_id for sink_id, _payload in routed] == ["factory-a", "factory-b"]
    first = routed[0][1]
    assert first["order_id"] == "o-1"
    assert first["where"] == "cloud_factory"
    assert first["graphtype"] == "cloud_factory"
    assert first["why"] == "fix the switch"
    assert "sink_id" not in first
    assert "order_id" not in routed[1][1]
    assert routed[1][1]["where"] == "cloud_remote"


def test_forward_reaches_only_the_live_output(monkeypatch) -> None:
    sent: list[tuple[str, dict]] = []
    node = Switch()
    node._member_id = "switch-1"
    node._root_tag = "samdesk::switch-1"
    node._redis = object()

    def sinks(_tag: str, pin: str) -> list[dict[str, str]]:
        if pin == PIN_UPPER:
            return [{"sink_id": "factory-a", "graphtype": "cloud_factory"}]
        return [{"sink_id": "factory-b", "graphtype": "cloud_remote"}]

    monkeypatch.setattr("switch_app.connected_addressed_sinks", sinks)
    monkeypatch.setattr("switch_app.work_wire.load_work", lambda _redis, _key: _order())

    def dispatch(_redis, sink_id, payload):
        sent.append((sink_id, dict(payload)))
        return payload.get("order_id", "")

    monkeypatch.setattr("switch_app.work_wire.dispatch_work", dispatch)
    node._forward("WORK:o-1")
    assert [row[0] for row in sent] == ["factory-a"]
    assert sent[0][1]["where"] == "cloud_factory"
    sent.clear()
    node.toggle()
    node._forward("WORK:o-1")
    assert [row[0] for row in sent] == ["factory-b"]
    assert sent[0][1]["order_id"] == "o-1"


def test_forward_ignores_a_package_for_someone_else(monkeypatch) -> None:
    sent: list[str] = []
    node = Switch()
    node._member_id = "switch-1"
    node._redis = object()
    fields = _order()
    fields["sink_id"] = "other"
    monkeypatch.setattr("switch_app.work_wire.load_work", lambda _redis, _key: fields)
    monkeypatch.setattr(
        "switch_app.work_wire.dispatch_work",
        lambda _redis, sink_id, _payload: sent.append(sink_id),
    )
    node._forward("WORK:o-1")
    assert sent == []


def test_forward_drops_a_missing_hash(monkeypatch) -> None:
    node = Switch()
    node._member_id = "switch-1"
    node._redis = object()

    def missing(_redis, _key):
        raise ValueError("missing")

    monkeypatch.setattr("switch_app.work_wire.load_work", missing)
    monkeypatch.setattr(
        "switch_app.work_wire.dispatch_work",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("dispatched")),
    )
    node._forward("WORK:gone")


def test_arm_clip_keeps_the_segment_on_the_node() -> None:
    rect = (0.0, 0.0, 100.0, 80.0)
    assert clip_segment((10.0, 10.0), (40.0, 30.0), rect) == ((10.0, 10.0), (40.0, 30.0))
    assert clip_segment((-20.0, 10.0), (-5.0, 20.0), rect) is None
    clipped = clip_segment((-20.0, 40.0), (50.0, 40.0), rect)
    assert clipped is not None
    assert clipped[0] == (0.0, 40.0)
    assert clipped[1] == (50.0, 40.0)
    assert intersect_rects((0, 0, 10, 10), (20, 20, 30, 30)) is None
    assert intersect_rects((0, 0, 10, 10), (5, 5, 15, 15)) == (5, 5, 10, 10)
