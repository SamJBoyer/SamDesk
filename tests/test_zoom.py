import pytest
from megadesk_contracts.zoom import (
    GRID_BASE,
    SCROLL_STEP,
    ZOOM_MAX,
    ZOOM_MIN,
    clamp_zoom,
    display_to_world,
    grid_spacing,
    lock_scroll_offset,
    pan_after_zoom,
    scale_point,
    screen_to_grid,
    scaled_size,
    scaled_span,
    scroll_after_wheel,
    snap_point_to_unit,
    snap_px,
    snap_style,
    snap_to_unit,
    unit_step,
    wheel_steps,
    world_to_display,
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


def test_display_mapping_is_pixel_snapped() -> None:
    x, y = world_to_display((10.4, 3.7), 1.1, (0.3, 0.8))
    assert x == float(int(x))
    assert y == float(int(y))
    assert snap_px(1.4) == 1.0
    assert snap_px(1.5) == 2.0


def test_screen_to_grid_follows_the_pointer() -> None:
    mouse = (640.0, 360.0)
    ref_screen = (200.0, 80.0)
    ref_grid = (40.0, 10.0)
    grid = screen_to_grid(mouse, ref_screen, ref_grid)
    assert grid == [480.0, 290.0]
    elsewhere = screen_to_grid((100.0, 90.0), ref_screen, ref_grid)
    assert elsewhere != grid


def test_zoom_pan_changes_with_cursor_origin() -> None:
    pan = [0.0, 0.0]
    a = pan_after_zoom(pan, 1.0, 1.1, (80.0, 80.0))
    b = pan_after_zoom(pan, 1.0, 1.1, (400.0, 300.0))
    assert a != b
    world = display_to_world((80.0, 80.0), 1.0, pan)
    kept = display_to_world((80.0, 80.0), 1.1, a)
    assert kept[0] == pytest.approx(world[0])
    assert kept[1] == pytest.approx(world[1])


def test_pan_keeps_anchor_world_point() -> None:
    pan = [0.0, 0.0]
    old, new = 1.0, 1.1
    origin = [200.0, 100.0]
    world = display_to_world(origin, old, pan)
    new_pan = pan_after_zoom(pan, old, new, origin)
    again = display_to_world(origin, new, new_pan)
    assert again[0] == pytest.approx(world[0])
    assert again[1] == pytest.approx(world[1])


def test_repeated_zoom_does_not_drift_world() -> None:
    world = (70.0, 160.0)
    zoom = 1.0
    pan = [0.0, 0.0]
    origin = (200.0, 100.0)
    for delta in (1, 1, -1, -1, 1, -1, 1, 1, -1, -1):
        new = zoom_after_wheel(zoom, delta)
        if abs(new - zoom) < 1e-12:
            continue
        pan = pan_after_zoom(pan, zoom, new, origin)
        zoom = new
    display = world_to_display(world, zoom, pan)
    recovered = display_to_world(display, zoom, pan)
    assert recovered[0] == pytest.approx(world[0], abs=0.6)
    assert recovered[1] == pytest.approx(world[1], abs=0.6)


def test_snapped_edges_preserve_non_overlap() -> None:
    left_a, width_a = 0.0, 100.0
    left_b, width_b = 110.0, 100.0
    assert left_a + width_a <= left_b
    for zoom in (0.4, 0.5, 0.8, 1.0, 1.1, 1.5, 2.0, 2.5):
        for pan in (0.0, 3.2, -7.8):
            right_a = snap_px((left_a + width_a) * zoom + pan)
            left_b_px = snap_px(left_b * zoom + pan)
            assert right_a <= left_b_px
            assert scaled_span(left_a, width_a, zoom, pan) == int(
                right_a - snap_px(left_a * zoom + pan)
            )
            assert scaled_span(left_b, width_b, zoom, pan) >= 1


def test_grid_coarsens_when_zooming_out() -> None:
    assert grid_spacing(1.0) == int(GRID_BASE)
    assert grid_spacing(0.4) > grid_spacing(1.0)
    assert grid_spacing(2.5) < grid_spacing(1.0)
    assert grid_spacing(0.4) % 1 == 0


def test_unit_step_grows_as_zoom_shrinks() -> None:
    assert unit_step(1.0) == 1.0
    assert unit_step(0.4) >= unit_step(1.0)
    assert snap_to_unit(13.4, 1.0) == 13.0
    snapped = snap_point_to_unit((13.4, 8.2), 0.4)
    assert snapped[0] == snap_to_unit(13.4, 0.4)
    assert snapped[1] == snap_to_unit(8.2, 0.4)


def test_scroll_is_locked_to_increments_of_ten() -> None:
    assert SCROLL_STEP == 10.0
    offset = 0.0
    for _ in range(10):
        offset = scroll_after_wheel(offset, -1)
    assert offset == 100.0
    # A large OS wheel delta is still one notch.
    assert scroll_after_wheel(offset, 120) == 90.0
    assert scroll_after_wheel(90.0, -120) == 100.0
    assert scroll_after_wheel(0.0, 1) == 0.0
    assert lock_scroll_offset(14.0) == 10.0
    assert lock_scroll_offset(15.0) == 20.0
    assert scroll_after_wheel(14.0, 0) == 10.0
    # The short tail of a list is reachable; the step back lands on the grid.
    assert scroll_after_wheel(40.0, -1, limit=47) == 47.0
    assert scroll_after_wheel(47.0, 1, limit=47) == 40.0
    # A resting offset in the last half-step stays on the end. Snapping to the
    # previous full step would hide that tail.
    assert lock_scroll_offset(45.0, limit=47) == 47.0
    assert lock_scroll_offset(46.0, limit=47) == 47.0
    assert lock_scroll_offset(44.0, limit=47) == 40.0
    assert lock_scroll_offset(5.0, limit=6) == 6.0


def test_theme_style_snaps_to_pixels() -> None:
    assert snap_style(10 * 1.1, 10) == 11.0
    assert snap_style(1.4 * 0.4, 1.4) == 1.0
    assert snap_style(0.2 * 0.4, 0.2) == 0.0
