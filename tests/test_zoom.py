import pytest
from megadesk_contracts.zoom import (
    GRID_BASE,
    ZOOM_MAX,
    ZOOM_MIN,
    clamp_zoom,
    display_to_world,
    grid_spacing,
    pan_after_zoom,
    scale_point,
    screen_to_grid,
    scaled_size,
    scaled_span,
    snap_origin_to_peers,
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


def test_peer_snap_aligns_each_axis_independently() -> None:
    snapped = snap_origin_to_peers(
        (108.0, 40.4), (160, 120), [(100.0, 200.0, 160, 120)], 1.0
    )
    assert snapped == [100.0, 40.0]


def test_peer_snap_aligns_right_and_bottom_edges() -> None:
    snapped = snap_origin_to_peers(
        (146.0, 26.0), (40, 20), [(100.0, 0.0, 80, 40)], 1.0
    )
    assert snapped == [140.0, 20.0]


def test_peer_snap_aligns_centers() -> None:
    snapped = snap_origin_to_peers(
        (44.0, 44.0), (10, 10), [(40.0, 0.0, 20, 100)], 1.0
    )
    assert snapped == [45.0, 45.0]


def test_peer_snap_abuts_a_neighbor() -> None:
    snapped = snap_origin_to_peers(
        (147.0, 76.0), (30, 10), [(100.0, 0.0, 40, 80)], 1.0
    )
    assert snapped == [140.0, 80.0]


def test_peer_snap_picks_the_nearest_guide() -> None:
    snapped = snap_origin_to_peers(
        (20.0, 0.4),
        (10, 10),
        [(0.0, 100.0, 10, 10), (24.0, 100.0, 10, 10)],
        1.0,
    )
    assert snapped[0] == 24.0
    assert snapped[1] == snap_to_unit(0.4, 1.0)


def test_peer_snap_falls_back_to_the_unit_grid_when_far() -> None:
    origin = (13.4, 8.6)
    peers = [(200.0, 200.0, 40, 20)]
    assert snap_origin_to_peers(origin, (40, 20), peers, 1.0) == snap_point_to_unit(
        origin, 1.0
    )
    assert snap_origin_to_peers(origin, (40, 20), [], 1.0) == snap_point_to_unit(
        origin, 1.0
    )


def test_peer_snap_radius_is_in_screen_pixels() -> None:
    near = snap_origin_to_peers((103.0, 0.0), (10, 10), [(100.0, 50.0, 10, 10)], 2.0)
    far = snap_origin_to_peers((105.0, 0.2), (10, 10), [(100.0, 50.0, 10, 10)], 2.0)
    assert near[0] == 100.0
    assert far[0] == snap_to_unit(105.0, 2.0)


def test_theme_style_snaps_to_pixels() -> None:
    assert snap_style(10 * 1.1, 10) == 11.0
    assert snap_style(1.4 * 0.4, 1.4) == 1.0
    assert snap_style(0.2 * 0.4, 0.2) == 0.0
