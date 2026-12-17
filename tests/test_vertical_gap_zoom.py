"""Wheel zoom keeps the gap between stacked nodes proportional.

Node positions snap once. Node heights used to be the sum of per-row rounding,
so a tall node gained or lost a row's worth of pixels on each notch and the
gap under it jumped. Vertical metrics now floor, and the canvas pads each
node up to ``round(H1 * zoom)``.
"""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from samdesk_canvas.board.fonts import node_font_tag
from samdesk_ui.node_select import content_rect_to_border
from samdesk_ui.zoom import ZOOM_MAX, ZOOM_MIN

pytestmark = pytest.mark.canvas

GAP = 40.0
# One frame draws the new metrics with the old spacer; the next corrects it.
SETTLE_FRAMES = 3


def _border(tag: str) -> tuple[float, float, float, float]:
    rect = content_rect_to_border(dpg.get_item_state(tag) or {})
    assert rect is not None, f"{tag} has no border"
    return rect


def _gap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], axis: str) -> float:
    if axis == "y":
        return b[1] - a[3]
    return b[0] - a[2]


def test_stacked_gaps_stay_proportional_across_the_wheel(harness) -> None:
    """Merge Resolver, Issue Selector, Switch, and Pulse, 40 world px apart."""
    merge = harness.drop("MergeResolver", position=(80.0, 80.0))
    wd = harness.drop("IssueSelector", position=(80.0, 520.0))
    switch = harness.drop("Switch", position=(80.0, 900.0))
    pulse = harness.drop("Pulse", position=(80.0, 1200.0))
    side = harness.drop("Pulse", position=(640.0, 80.0))

    # A short empty board hides the row-count error. Open the wells up.
    merge.set("max_depth", 6)
    merge.fire("max_depth", 6)
    wd.set("max_depth", 8)
    wd.fire("max_depth", 8)
    # The depth goes to the runner; the wells grow when its answer arrives.
    harness.settle()
    harness.pump(SETTLE_FRAMES)

    stack = (("MergeResolver", merge), ("IssueSelector", wd), ("switch", switch), ("pulse", pulse))
    sizes = {name: _border(node.tag_prefix) for name, node in stack}

    def span(rect: tuple[float, float, float, float]) -> tuple[float, float]:
        return rect[2] - rect[0], rect[3] - rect[1]

    x0, y = 80.0, 60.0
    for name, node in stack:
        _w, h = span(sizes[name])
        harness._place(node.member_id, (x0, y))
        y += h + GAP
    merge_w, _merge_h = span(sizes["MergeResolver"])
    harness._place(side.member_id, (x0 + merge_w + GAP, 60.0))
    harness.settle()
    harness.pump(SETTLE_FRAMES)

    def check(zoom: float) -> None:
        rects = {name: _border(node.tag_prefix) for name, node in stack}
        rects["side"] = _border(side.tag_prefix)
        expected = GAP * zoom
        above = None
        for name, _node in stack:
            if above is not None:
                gap = _gap(rects[above], rects[name], "y")
                assert abs(gap - expected) <= 2.0, (
                    f"vertical {above} → {name} at {zoom:.3f}: "
                    f"gap {gap:.1f}px, proportional {expected:.1f}px"
                )
                assert gap > 2.0, f"{above} touches {name} at {zoom:.3f}"
            above = name
        horizontal = _gap(rects["MergeResolver"], rects["side"], "x")
        assert abs(horizontal - expected) <= 2.0, (
            f"horizontal MergeResolver → pulse at {zoom:.3f}: "
            f"gap {horizontal:.1f}px, proportional {expected:.1f}px"
        )

    assert node_font_tag(1.0) == "font_node_16"
    check(harness.board.zoom)

    while harness.board.zoom < ZOOM_MAX - 1e-9:
        before = harness.board.zoom
        harness.board.zoom_by(1, origin=(0.0, 0.0))
        if abs(harness.board.zoom - before) < 1e-9:
            break
        harness.pump(SETTLE_FRAMES)
        check(harness.board.zoom)
    assert harness.board.zoom == pytest.approx(ZOOM_MAX)

    while harness.board.zoom > ZOOM_MIN + 1e-9:
        before = harness.board.zoom
        harness.board.zoom_by(-1, origin=(0.0, 0.0))
        if abs(harness.board.zoom - before) < 1e-9:
            break
        harness.pump(SETTLE_FRAMES)
        check(harness.board.zoom)
    assert harness.board.zoom == pytest.approx(ZOOM_MIN)
    assert node_font_tag(harness.board.zoom) == "font_node_6"
