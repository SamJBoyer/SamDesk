"""Cable multiplexer: clockwise switch, dead pins, save/load, zoom."""

from __future__ import annotations

import json

import pytest

from samdesk_ui.mux import (
    DOT_R,
    MUX,
    next_index,
    selection_tooltip,
    selected_index,
    set_mux_tooltip,
    slot_points,
)

pytestmark = pytest.mark.canvas


def test_three_positions_sit_clockwise_from_the_top() -> None:
    top, right, left = slot_points(3, 112, zoom=1.0)
    center = 56.0
    assert top[0] == pytest.approx(center)
    assert top[1] < center
    assert right[0] > center and right[1] > center
    assert left[0] < center and left[1] > center
    assert right[1] == pytest.approx(left[1])


def test_four_positions_are_the_cardinal_points() -> None:
    top, east, bottom, west = slot_points(4, 100, zoom=1.0)
    assert top[1] < east[1] == pytest.approx(50)
    assert east[0] > top[0]
    assert bottom[1] > east[1]
    assert west[0] < top[0]


def test_next_index_wraps() -> None:
    assert [next_index(i, 2) for i in range(2)] == [1, 0]
    assert [next_index(i, 4) for i in range(4)] == [1, 2, 3, 0]
    assert selected_index(("signal", "gate", "color"), "color") == 2
    assert selected_index(("signal", "gate"), "nope") == 0
    assert selection_tooltip("signal", "signal") == "signal · click switches"
    assert selection_tooltip("upper", "when") == "upper · when · click switches"


def test_builder_rejects_a_bad_position_list() -> None:
    from samdesk_ui.layout import cable_mux

    with pytest.raises(ValueError, match="2 to 4"):
        cable_mux("node", "mux", [("only", "signal")], role="out", node="CableMux")
    with pytest.raises(ValueError, match="2 to 4"):
        cable_mux(
            "node",
            "mux",
            [("a", "signal")] * 5,
            role="out",
            node="CableMux",
        )
    with pytest.raises(ValueError, match="unique"):
        cable_mux(
            "node",
            "mux",
            [("signal", "signal"), ("signal", "gate")],
            role="out",
            node="CableMux",
        )
    with pytest.raises(ValueError, match="unknown cable kind"):
        cable_mux(
            "node",
            "mux",
            [("a", "signal"), ("b", "nope")],
            role="out",
            node="CableMux",
        )


def _pin(member, name: str, role: str) -> str:
    return f"samdesk::{member.member_id}::{name}.{role}"


def _mux(member) -> str:
    return f"samdesk::{member.member_id}::mux"


def _add(harness, side: str, mux: str = "signal", position=(80.0, 80.0)):
    """Ask the runner for a CableMux (``add_member``); its view arrives with the design event."""
    member_id = harness.board.viewer.add_node(
        "CableMux",
        position=position,
        parameters={"SIDE": side, "MUX": mux},
    )
    assert member_id, "the viewer sent no add_member"
    harness.wait_until(
        lambda: member_id in harness.model.members,
        message="the runner to add the CableMux",
    )
    harness.settle()
    return harness.model.members[member_id]


def _saved(harness) -> dict:
    """Ask the runner to save, then read the graph file it wrote."""
    harness.board.save_graph()
    harness.settle()
    return json.loads(harness.graph_path.read_text(encoding="utf-8"))


def _click(tag: str) -> None:
    """Fire the body's click handler, the way a press on the ring does."""
    import dearpygui.dearpygui as dpg

    children = dpg.get_item_children(f"{tag}::handlers")
    found: list = []
    if isinstance(children, dict):
        for group in children.values():
            if group:
                found.extend(group)
    elif children:
        found.extend(children)
    assert found, f"{tag} has no click handler"
    handler = found[0]
    callback = dpg.get_item_callback(handler)
    assert callback is not None
    callback(handler, None, dpg.get_item_user_data(handler))


def _live(tag: str) -> bool:
    import dearpygui.dearpygui as dpg

    meta = dpg.get_item_user_data(tag)
    assert isinstance(meta, dict)
    return bool(meta["live"])


def test_a_custom_tooltip_survives_a_click(harness) -> None:
    """A multiplexer status line stays on the ring when the selection steps."""
    member = _add(harness, "out")
    tag = _mux(member)
    line = "WORK_ORDER mode · factory picks the branch"
    set_mux_tooltip(tag, line)

    import dearpygui.dearpygui as dpg

    assert dpg.get_value(f"{tag}::tip_text") == line
    _click(tag)
    harness.pump(1)
    assert dpg.get_value(f"{tag}::tip_text") == line


def test_clicking_the_body_cycles_clockwise_and_wraps(harness) -> None:
    from samdesk_ui import layout

    member = _add(harness, "out")
    tag = _mux(member)
    order = ("signal", "gate", "color")
    assert layout.mux_selected(tag) == ("signal", "signal")
    assert _live(_pin(member, "signal", "out")) is True
    assert _live(_pin(member, "gate", "out")) is False
    assert _live(_pin(member, "color", "out")) is False

    import dearpygui.dearpygui as dpg

    for step in range(1, 4):
        _click(tag)
        harness.pump(1)
        name = order[step % 3]
        assert layout.mux_selected(tag) == (name, name)
        assert dpg.get_value(f"{tag}::tip_text") == f"{name} · click switches"
        for other in order:
            assert _live(_pin(member, other, "out")) is (other == name)


def test_switching_cuts_cables_from_the_model_and_the_file(harness) -> None:
    src = _add(harness, "out", position=(80.0, 80.0))
    dst = _add(harness, "in", position=(520.0, 80.0))
    ok, note = harness.board.connect(
        _pin(src, "signal", "out"), _pin(dst, "signal", "in")
    )
    assert ok, note
    harness.settle()
    assert len(_saved(harness)["connections"]) == 1

    _click(_mux(src))
    harness.settle()

    assert harness.model.connections == []
    assert harness.board.cables.links == {}
    saved = _saved(harness)
    assert saved["connections"] == []
    assert saved["members"][src.member_id]["parameters"]["MUX"] == "gate"
    assert saved["members"][src.member_id]["parameters"]["SIDE"] == "out"
    assert saved["members"][dst.member_id]["parameters"]["SIDE"] == "in"


def test_a_dead_position_refuses_a_cable_like_a_kind_mismatch(harness) -> None:
    src = _add(harness, "out", position=(80.0, 80.0))
    dst = _add(harness, "in", position=(520.0, 80.0))
    _click(_mux(dst))
    harness.pump(1)
    assert _live(_pin(dst, "signal", "in")) is False
    assert _live(_pin(dst, "gate", "in")) is True

    refused, note = harness.board.connect(
        _pin(src, "signal", "out"), _pin(dst, "signal", "in")
    )
    assert refused is False
    assert note == "blocked — signal cannot feed a signal pin"
    assert harness.board.cables.links == {}

    mismatch, mismatch_note = harness.board.connect(
        _pin(src, "signal", "out"), _pin(dst, "gate", "in")
    )
    assert mismatch is False
    assert mismatch_note == "blocked — signal cannot feed a gate pin"
    assert harness.board.cables.links == {}


def test_the_selection_survives_save_and_load(harness) -> None:
    from samdesk_ui import layout

    member = _add(harness, "out", mux="signal", position=(80.0, 120.0))
    _click(_mux(member))
    _click(_mux(member))
    harness.settle()
    assert layout.mux_selected(_mux(member)) == ("color", "color")

    saved = _saved(harness)
    assert saved["members"][member.member_id]["parameters"]["MUX"] == "color"

    # Close the view and view the graph again: the views are rebuilt from the
    # runner's design.
    harness.board.viewer.detach()
    harness.pump(2)
    harness.view_graph("graph")
    harness.wait_until(
        lambda: member.member_id in harness.model.members and layout.mux_selected(_mux(member)) is not None,
        message="the CableMux view to be rebuilt",
    )

    tag = _mux(member)
    assert layout.mux_selected(tag) == ("color", "color")
    assert _live(_pin(member, "color", "out")) is True
    assert _live(_pin(member, "signal", "out")) is False
    assert _live(_pin(member, "gate", "out")) is False
    assert harness.model.connections == []


def _mark_span(cfg: dict) -> float:
    """Pixel size of one position mark (circle, square, or triangle)."""
    if "radius" in cfg:
        return float(cfg["radius"]) * 2.0
    if "pmin" in cfg:
        pmin, pmax = cfg["pmin"], cfg["pmax"]
        return max(float(pmax[0] - pmin[0]), float(pmax[1] - pmin[1]))
    xs = [float(cfg[key][0]) for key in ("p1", "p2", "p3")]
    ys = [float(cfg[key][1]) for key in ("p1", "p2", "p3")]
    return max(max(xs) - min(xs), max(ys) - min(ys))


def test_the_mux_and_its_pins_scale_and_stay_hittable(harness) -> None:
    import math

    import dearpygui.dearpygui as dpg
    from samdesk_canvas.board import theme
    from samdesk_ui.hit_test import item_state, pointer_inside, screen_rect
    from samdesk_ui.zoom import ZOOM_MAX, ZOOM_MIN, scaled_size

    member = _add(harness, "out", position=(120.0, 120.0))
    body = _mux(member)
    # Node attributes do not publish a screen rect; the label is the row the
    # pin is centered on, and the theme hover radius is the grab target.
    labels = [f"{_pin(member, name, 'out')}::label" for name in ("signal", "gate", "color")]

    def hover_radius() -> float:
        for item, base, other in theme._STYLE_ZOOM:
            if other is None and abs(float(base) - 12.0) < 1e-6 and dpg.does_item_exist(item):
                value = dpg.get_value(item)
                if isinstance(value, (list, tuple)):
                    return float(value[0])
                return float(value)
        raise AssertionError("pin hover radius is not on the canvas theme")

    def check(zoom: float) -> None:
        rect = screen_rect(item_state(body))
        assert rect is not None, f"mux body has no rect at {zoom:.3f}"
        width = rect[2] - rect[0]
        height = rect[3] - rect[1]
        expect = scaled_size(MUX, zoom)
        assert abs(width - expect) <= 3, f"body width {width} at {zoom:.3f}, want {expect}"
        assert abs(height - expect) <= 3, f"body height {height} at {zoom:.3f}, want {expect}"
        side = float(expect)
        signal = dpg.get_item_configuration(f"{body}::dot::signal")
        assert float(signal["radius"]) == pytest.approx(DOT_R * zoom, abs=0.6)
        for name in ("signal", "gate", "color"):
            cfg = dpg.get_item_configuration(f"{body}::dot::{name}")
            span = _mark_span(cfg)
            # Dead marks draw a little smaller. They stay in proportion to the
            # ring, including at the bottom of the zoom range.
            assert span >= 0.8 * DOT_R * zoom, f"{name} mark is {span:.1f}px at {zoom:.3f}"
            if "center" in cfg:
                cx, cy = cfg["center"]
            elif "pmin" in cfg:
                cx = (cfg["pmin"][0] + cfg["pmax"][0]) / 2.0
                cy = (cfg["pmin"][1] + cfg["pmax"][1]) / 2.0
            else:
                cx = (cfg["p1"][0] + cfg["p2"][0] + cfg["p3"][0]) / 3.0
                cy = (cfg["p1"][1] + cfg["p2"][1] + cfg["p3"][1]) / 3.0
            assert 0.0 < float(cx) < side and 0.0 < float(cy) < side, (name, zoom, cx, cy)
        hover = hover_radius()
        assert hover >= 4.0
        assert hover == pytest.approx(max(1, round(12.0 * zoom)), abs=1.0)
        font = max(6, math.floor(16 * zoom))
        for label in labels:
            box = screen_rect(item_state(label))
            assert box is not None, f"{label} has no rect at {zoom:.3f}"
            assert box[2] - box[0] >= 8 and box[3] - box[1] >= font - 2
            center = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
            assert pointer_inside(label, center), f"{label} misses its center at {zoom:.3f}"

    harness.pump(2)
    check(harness.board.zoom)

    while harness.board.zoom < ZOOM_MAX - 1e-9:
        before = harness.board.zoom
        harness.board.zoom_by(1, origin=(0.0, 0.0))
        if abs(harness.board.zoom - before) < 1e-9:
            break
        harness.pump(2)
        check(harness.board.zoom)
    assert harness.board.zoom == pytest.approx(ZOOM_MAX)

    while harness.board.zoom > ZOOM_MIN + 1e-9:
        before = harness.board.zoom
        harness.board.zoom_by(-1, origin=(0.0, 0.0))
        if abs(harness.board.zoom - before) < 1e-9:
            break
        harness.pump(2)
        check(harness.board.zoom)
    assert harness.board.zoom == pytest.approx(ZOOM_MIN)
    # Redrawing the ring must leave the click handler in place.
    from samdesk_ui import layout

    _click(body)
    assert layout.mux_selected(body) == ("gate", "gate")


def test_every_pin_kind_has_a_mux_mark() -> None:
    """A multiplexer draws each position with that kind's own mark.

    The table was written before the WHATWHY/WHERE rename (#416); a kind
    missing here falls back to a filled circle and reads as a signal pin.
    """
    from samdesk_ui import mux
    from samdesk_ui.cables import PIN_KINDS

    assert set(PIN_KINDS) <= set(mux._MARKS), sorted(set(PIN_KINDS) - set(mux._MARKS))
    assert set(mux._MARKS) <= set(PIN_KINDS), sorted(set(mux._MARKS) - set(PIN_KINDS))
