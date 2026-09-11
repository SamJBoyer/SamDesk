import pytest
from megadesk_contracts.zoom import (
    ZOOM_MAX,
    ZOOM_MIN,
    clamp_zoom,
    scale_point,
    scaled_size,
    wheel_steps,
    zoom_after_wheel,
)


def test_wheel_zooms_in_and_out() -> None:
    zoomed_in = zoom_after_wheel(1.0, 1)
    zoomed_out = zoom_after_wheel(1.0, -1)
    assert zoomed_in > 1.0
    assert zoomed_out < 1.0


def test_large_os_deltas_count_as_one_notch() -> None:
    assert wheel_steps(120) == 1.0
    assert wheel_steps(-120) == -1.0
    assert zoom_after_wheel(1.0, 120) == zoom_after_wheel(1.0, 1)


def test_zoom_stays_in_range() -> None:
    assert clamp_zoom(0.01) == ZOOM_MIN
    assert clamp_zoom(9.0) == ZOOM_MAX
    assert zoom_after_wheel(ZOOM_MIN, -1) == ZOOM_MIN
    assert zoom_after_wheel(ZOOM_MAX, 1) == ZOOM_MAX


def test_relative_spacing_is_preserved() -> None:
    a = (70.0, 160.0)
    b = (430.0, 110.0)
    c = (880.0, 50.0)
    origin = (200.0, 100.0)
    ratio = 0.5
    sa, sb, sc = (scale_point(p, origin, ratio) for p in (a, b, c))

    def dist(p, q) -> float:
        return ((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2) ** 0.5

    assert dist(sa, sb) / dist(a, b) == pytest.approx(ratio)
    assert dist(sb, sc) / dist(b, c) == pytest.approx(ratio)
    assert dist(sa, sc) / dist(a, c) == pytest.approx(ratio)


def test_widget_sizes_scale_with_zoom() -> None:
    assert scaled_size(216, 0.5) == 108
    assert scaled_size(216, 1.0) == 216
    assert scaled_size(1, 0.1) == 1
