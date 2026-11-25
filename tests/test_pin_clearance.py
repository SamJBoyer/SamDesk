"""Pins on one edge must not cover each other.

ImNodes draws a pin at the vertical center of its attribute and keeps the
first pin when two centers are the same distance from the cursor. A bare
attribute has no height, so several of them land on one point and the pin
underneath cannot be grabbed. The outlines have to clear too: a quad's
corner sticks out of a triangle that shares its center.
"""

from __future__ import annotations

import ctypes

import pytest

import node_harness as nh
from samdesk_canvas.board.samdesk_registry import all_fe_specs
from samdesk_ui import node_select
from samdesk_ui.zoom import snap_style

pytestmark = pytest.mark.canvas

# ImNodes pin shapes, in the order Dear PyGui stores them.
_CIRCLE = (0, 1)
_TRIANGLE = (2, 3)
_QUAD = (4, 5)


def _half(shape: int, zoom: float) -> float:
    if shape in _CIRCLE:
        return snap_style(6.5 * zoom, 6.5)
    if shape in _TRIANGLE:
        return snap_style(11 * zoom, 11) / 2
    if shape in _QUAD:
        return snap_style(8.5 * zoom, 8.5) / 2
    raise AssertionError(f"unknown pin shape {shape}")


def _pins() -> list[tuple[float, float, int]]:
    editor = node_select._editor_ptr()
    assert editor is not None, "node editor context is missing"
    base = int(editor)
    pool = node_select._vector(base + node_select._POOL)
    assert pool is not None
    flags = node_select._in_use(base + node_select._POOL, pool.Size)
    assert flags is not None
    found = []
    for index, live in enumerate(flags):
        if not live:
            continue
        rec = pool.Data + index * node_select._PIN_STRIDE
        x = ctypes.c_float.from_address(rec + 32).value
        y = ctypes.c_float.from_address(rec + 36).value
        shape = ctypes.c_int.from_address(rec + 28).value
        found.append((x, y, shape))
    return found


def _overlaps(pins: list[tuple[float, float, int]], zoom: float) -> list[str]:
    bad = []
    for i, (x0, y0, s0) in enumerate(pins):
        for x1, y1, s1 in pins[i + 1 :]:
            if abs(x0 - x1) > 2:
                continue
            gap = abs(y0 - y1)
            need = _half(s0, zoom) + _half(s1, zoom)
            if gap + 0.5 < need:
                bad.append(f"{gap:.1f}px apart, outlines need {need:.1f}px")
    return bad


def test_same_edge_pins_do_not_cover_each_other() -> None:
    names = sorted({spec.name for spec in all_fe_specs()})
    problems: list[str] = []
    with nh.NodeStage() as stage:
        for name in names:
            stage.host(name, "empty")
            for zoom in (1.0, 2.0):
                stage.set_zoom(zoom)
                for note in _overlaps(_pins(), zoom):
                    problems.append(f"{name} zoom {zoom}: {note}")
    assert not problems, "pins on one edge overlap:\n" + "\n".join(problems)
