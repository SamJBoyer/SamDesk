"""Agent node faces: geometry, palette, gaze and huddle math. No display."""

from __future__ import annotations

import math
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "source" / "Nodes" / "Agent"))

import agent_faces as faces  # noqa: E402


def _bounds(pts: list[list[float]]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), max(xs), min(ys), max(ys)


def test_every_shape_is_a_closed_polygon_around_its_center() -> None:
    cx, cy, r = 32.0, 32.0, faces.FACE_R
    for shape in faces.SHAPES:
        pts = faces.shape_points(shape, cx, cy, r)
        assert len(pts) >= 3, shape
        assert all(len(p) == 2 for p in pts), shape
        xmin, xmax, ymin, ymax = _bounds(pts)
        assert xmin < cx < xmax, shape
        assert ymin < cy < ymax, shape
        far = max(math.hypot(x - cx, y - cy) for x, y in pts)
        assert far <= r * 1.35, (shape, far / r)


def _crossings_at(pts: list[list[float]], y: float) -> list[float]:
    """Where the polygon edges cross the horizontal line ``y``."""
    hits: list[float] = []
    for i, (x0, y0) in enumerate(pts):
        x1, y1 = pts[(i + 1) % len(pts)]
        if y0 != y1 and (y0 - y) * (y1 - y) <= 0.0:
            hits.append(x0 + (x1 - x0) * (y - y0) / (y1 - y0))
    return hits


def test_shapes_are_wide_enough_for_their_eyes() -> None:
    r = faces.FACE_R
    for shape in faces.SHAPES:
        spread, eye_rx, eye_ry = faces.eye_geometry(shape, r)
        drop = faces.eye_offset_y(shape, r)
        assert 0.0 < spread < r
        assert 0.0 < eye_rx < eye_ry < r * 0.5
        assert 0.0 <= drop <= r * 0.25
        row = _crossings_at(faces.shape_points(shape, 0.0, 0.0, r), drop)
        assert row, shape
        assert max(row) >= spread + eye_rx, shape
        assert min(row) <= -(spread + eye_rx), shape


def test_unknown_shape_falls_back_to_circle() -> None:
    assert faces.shape_points("blorp", 0.0, 0.0, 10.0) == faces.shape_points(
        "circle", 0.0, 0.0, 10.0
    )
    assert faces.normalize_shape("HEX") == "hex"
    assert faces.normalize_shape("  tablet ") == "tablet"
    assert faces.normalize_shape("") == faces.DEFAULT_SHAPE
    assert faces.normalize_shape("nope") == faces.DEFAULT_SHAPE
    assert faces.DEFAULT_SHAPE in faces.SHAPES


def test_palette_is_candy_and_forgiving() -> None:
    expected = {
        "violet",
        "cyan",
        "red",
        "yellow",
        "green",
        "orange",
        "blue",
        "pink",
        "teal",
        "indigo",
    }
    assert set(faces.COLORS) == expected
    assert all(len(rgba) == 4 and rgba[3] == 255 for rgba in faces.COLORS.values())
    assert faces.color_rgba("chartreuse") == faces.COLORS[faces.DEFAULT_COLOR]
    assert faces.color_rgba("") == faces.COLORS["violet"]
    assert faces.color_rgba(" CyAn ") == faces.COLORS["cyan"]
    # Eyes are ink, never costume.
    assert faces.EYE_INK == (22, 18, 26, 255)


def test_fmt_tokens_table() -> None:
    assert faces.fmt_tokens(0) == "0"
    assert faces.fmt_tokens(842) == "842"
    assert faces.fmt_tokens(999) == "999"
    assert faces.fmt_tokens(1000) == "1k"
    assert faces.fmt_tokens(1234) == "1.2k"
    assert faces.fmt_tokens(34000) == "34k"
    assert faces.fmt_tokens(1_100_000) == "1.1M"
    assert faces.fmt_tokens(-1234) == "-1.2k"
    assert len(faces.fmt_tokens(987_654_321)) <= 6


def test_gaze_stays_bounded_while_idle() -> None:
    gaze = faces.Gaze(random.Random(7))
    for step in range(300):
        gaze.update(1.0 / 60.0, step / 60.0, None)
        assert -1.2 <= gaze.x <= 1.2
        assert -1.2 <= gaze.y <= 1.2
        assert 0.0 <= gaze.blink <= 1.0


def test_gaze_honors_an_explicit_target() -> None:
    gaze = faces.Gaze(random.Random(3))
    gaze.update(1.0 / 60.0, 20.0, (0.8, -0.3))
    assert (gaze.tx, gaze.ty) == (0.8, -0.3)
    for step in range(60):
        gaze.update(1.0 / 60.0, 20.0 + step / 60.0, (0.8, -0.3))
    assert abs(gaze.x - 0.8) < 0.05
    assert abs(gaze.y + 0.3) < 0.05


def test_follow_vector_saturates_and_clamps() -> None:
    r = faces.FACE_R
    assert faces.follow_vector((0.0, 0.0), (0.0, 0.0), r) == (0.0, 0.0)
    for mouse in ((9999.0, 0.0), (-9999.0, 4000.0), (0.0, -9999.0), (500.0, 500.0)):
        gx, gy = faces.follow_vector((0.0, 0.0), mouse, r)
        assert abs(gx) <= 0.70 + 1e-9
        assert abs(gy) <= 0.58 + 1e-9
    far = faces.follow_vector((0.0, 0.0), (9999.0, 0.0), r)
    assert math.isclose(far[0], 0.70)
    near = faces.follow_vector((0.0, 0.0), (r * 3.0, 0.0), r)
    assert 0.0 < near[0] < 0.70
    wide = faces.follow_vector((0.0, 0.0), (r * 3.0, 0.0), r, reach=1.0)
    assert math.isclose(wide[0], 0.70)
    assert faces.follow_vector((10.0, 10.0), (10.0, 10.0), 0.0) == (0.0, 0.0)


def test_cluster_layout_is_deterministic_and_compact() -> None:
    r = 9.0
    for n in range(2, faces.MAX_CLUSTER + 1):
        seats = faces.cluster_layout(n, r)
        assert len(seats) == n
        assert seats == faces.cluster_layout(n, r)
        for dx, dy, scale in seats:
            assert 0.6 <= scale <= 1.0
            assert abs(dx) + scale * r <= 1.45 * r
            assert abs(dy) + scale * r <= 1.15 * r
        assert len({(round(dx, 3), round(dy, 3)) for dx, dy, _ in seats}) == n
    assert faces.cluster_layout(0, r) == []
    assert len(faces.cluster_layout(99, r)) == faces.MAX_CLUSTER
    scaled = faces.cluster_layout(4, 2.0 * r)
    assert all(
        math.isclose(a[0] * 2.0, b[0]) and math.isclose(a[1] * 2.0, b[1])
        for a, b in zip(faces.cluster_layout(4, r), scaled)
    )


def test_nominal_box_fits_the_face_with_halo_room() -> None:
    assert faces.FACE_PX == 64
    assert faces.FACE_R == 22.0
    assert faces.FACE_R * 1.3 <= faces.FACE_PX * 0.5
