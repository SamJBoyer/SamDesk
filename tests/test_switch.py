"""Switch routes one TASK to the selected output."""

from __future__ import annotations

import pytest

from switch_app import (
    PIN_LOWER,
    PIN_UPPER,
    Switch,
    clip_segment,
    intersect_rects,
    live_inputs,
    normalize_route,
    payloads_for,
    read_parameters,
    toggle,
)
from switch_app import _LIVE


def _order() -> dict[str, str]:
    return {
        "order_id": "o-1",
        "input_id": "switch-1",
        "repo_url": "https://github.com/acme/widgets",
        "what": "https://github.com/acme/widgets",
        "why": "fix the switch",
        "who": "grok",
        "when": "now",
        "where": "switch",
        "instructions": "fix the switch",
        "title": "route",
    }


def test_arm_shift_is_the_editor_lag() -> None:
    from switch_app import arm_shift

    assert arm_shift(None, (10.0, 10.0)) == (0.0, 0.0)
    assert arm_shift((10.0, 10.0), None) == (0.0, 0.0)
    assert arm_shift((10.0, 20.0), (10.0, 20.0)) == (0.0, 0.0)
    assert arm_shift((10.0, 20.0), (40.0, 25.0)) == (30.0, 5.0)


def test_label_width_keeps_the_whole_word() -> None:
    from samdesk_ui import layout

    one = layout.label_control_width(4)
    word = layout.label_control_width(35)
    assert word >= 35 + 2 * layout.FRAME_PADDING[0]
    assert word > one + 20
    assert word < layout.W_XS
    layout.mark_label_width("stage::trigger")
    assert layout.is_label_width("stage::trigger")
    layout.forget_prefix("stage")
    assert not layout.is_label_width("stage::trigger")


def test_route_defaults_to_the_upper_output() -> None:
    assert normalize_route(None) == PIN_UPPER
    assert normalize_route("nope") == PIN_UPPER
    assert normalize_route(" LOWER ") == PIN_LOWER
    assert Switch().route == PIN_UPPER
    assert Switch({"ROUTE": "lower"}).route == PIN_LOWER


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
    inputs = live_inputs(
        [
            {"input_id": "switch-1", "graphtype": "switch"},
            {"input_id": "factory-a", "graphtype": "CursorCloudFactory"},
            {"input_id": "factory-b", "graphtype": "CursorRemoteFactory"},
        ],
        member_id="switch-1",
    )
    routed = payloads_for(_order(), inputs)
    assert [input_id for input_id, _payload in routed] == ["factory-a", "factory-b"]
    first = routed[0][1]
    assert first["order_id"] == "o-1"
    assert first["where"] == "CursorCloudFactory"
    assert first["graphtype"] == "CursorCloudFactory"
    assert first["why"] == "fix the switch"
    assert "input_id" not in first
    assert "sink_id" not in first
    assert "order_id" not in routed[1][1]
    assert routed[1][1]["where"] == "CursorRemoteFactory"


def test_forward_reaches_only_the_live_output(monkeypatch) -> None:
    sent: list[tuple[str, dict]] = []
    node = Switch()
    node._member_id = "switch-1"
    node._root_tag = "samdesk::switch-1"
    node._redis = object()

    def inputs(_tag: str, pin: str) -> list[dict[str, str]]:
        if pin == PIN_UPPER:
            return [{"input_id": "factory-a", "graphtype": "CursorCloudFactory"}]
        return [{"input_id": "factory-b", "graphtype": "CursorRemoteFactory"}]

    monkeypatch.setattr("switch_app.connected_addressed_inputs", inputs)
    monkeypatch.setattr("switch_app.work_wire.load_work", lambda _redis, _key: _order())

    def dispatch(_redis, input_id, payload):
        sent.append((input_id, dict(payload)))
        return payload.get("order_id", "")

    monkeypatch.setattr("switch_app.work_wire.dispatch_work", dispatch)
    node._forward("WORK:o-1")
    assert [row[0] for row in sent] == ["factory-a"]
    assert sent[0][1]["where"] == "CursorCloudFactory"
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
    fields["input_id"] = "other"
    monkeypatch.setattr("switch_app.work_wire.load_work", lambda _redis, _key: fields)
    monkeypatch.setattr(
        "switch_app.work_wire.dispatch_work",
        lambda _redis, input_id, _payload: sent.append(input_id),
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


def _arrow_tip(tag: str) -> tuple[float, float]:
    import dearpygui.dearpygui as dpg

    config = dpg.get_item_configuration(tag)
    tip = config.get("p1")
    assert tip and len(tip) >= 2, config
    return (float(tip[0]), float(tip[1]))


@pytest.mark.canvas
def test_tap_shows_the_whole_word_on_a_narrow_face() -> None:
    import dearpygui.dearpygui as dpg
    import node_harness as nh
    from samdesk_ui import layout
    from switch_app import TAP

    with nh.NodeStage() as stage:
        stage.host("Switch")
        tag = f"{stage.member.hosted_tag()}::toggle"
        label = str(dpg.get_item_configuration(tag).get("label") or "")
        assert label == TAP == "tap"
        width = float(dpg.get_item_state(tag)["rect_size"][0])
        font = layout.first_existing_font("font_node_16", "font_body")
        text = dpg.get_text_size(label, font=font) if font else dpg.get_text_size(label)
        assert text is not None and width + 1 >= float(text[0])
        assert width < layout.W_XS


@pytest.mark.canvas
def test_arm_follows_the_editor_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    import node_harness as nh
    from switch_app import _LIVE

    with nh.NodeStage() as stage:
        stage.host("Switch")
        prefix = stage.member.hosted_tag()
        node = _LIVE[prefix]
        arrow = f"{prefix}::arm_line"
        before = _arrow_tip(arrow)
        node._origin = (10.0, 20.0)
        monkeypatch.setattr(node, "_editor_origin", lambda: (40.0, 25.0))
        node._paint_arm()
        after = _arrow_tip(arrow)
        assert after[0] - before[0] == pytest.approx(30.0, abs=1.5)
        assert after[1] - before[1] == pytest.approx(5.0, abs=1.5)
