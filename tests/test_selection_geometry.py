"""Box-selection geometry. No viewport — the overlap rule is pure."""

from samdesk_ui.node_select import (
    content_rect_to_border,
    nodes_in_box,
    normalize_box,
    rect_contains,
    rects_overlap,
    ring_segments,
)


def test_a_drag_box_includes_every_overlapping_node() -> None:
    rects = {
        "a": (10.0, 20.0, 110.0, 100.0),
        "b": (140.0, 30.0, 260.0, 120.0),
        "c": (10.0, 400.0, 110.0, 480.0),
    }
    box = normalize_box((300.0, 140.0), (0.0, 0.0))
    assert nodes_in_box(rects, box) == ["a", "b"]


def test_shared_edge_counts_as_inside_the_box() -> None:
    assert rects_overlap((0.0, 0.0, 10.0, 10.0), (10.0, 0.0, 20.0, 10.0))


def test_a_gap_leaves_the_node_out() -> None:
    assert not rects_overlap((0.0, 0.0, 10.0, 10.0), (12.0, 0.0, 20.0, 10.0))


def test_the_border_is_the_padded_size_shifted_back_onto_the_content() -> None:
    # rect_min sits inside the padding; rect_size is the border ImNodes draws.
    state = {
        "rect_min": [96, 76],
        "rect_max": [176, 139],
        "rect_size": [96, 79],
    }
    assert content_rect_to_border(state) == (88.0, 68.0, 184.0, 147.0)


def test_asymmetric_padding_shifts_each_axis_on_its_own() -> None:
    state = {
        "rect_min": [0, 0],
        "rect_max": [100, 40],
        "rect_size": [120, 56],
    }
    assert content_rect_to_border(state) == (-10.0, -8.0, 110.0, 48.0)


def test_a_missing_or_empty_node_state_has_no_border() -> None:
    assert content_rect_to_border({}) is None
    assert content_rect_to_border(
        {"rect_min": [0, 0], "rect_max": [0, 10], "rect_size": [10, 10]}
    ) is None


def test_an_outline_that_runs_under_a_panel_stops_at_the_board() -> None:
    # Node border crosses the left edge of the board. The left side is gone,
    # and nothing is stroked along the panel edge itself.
    board = (40.0, 0.0, 400.0, 300.0)
    segments = ring_segments((10.0, 20.0, 110.0, 80.0), board, pad=3.0)
    assert segments
    xs = [point[0] for segment in segments for point in segment]
    ys = [point[1] for segment in segments for point in segment]
    assert min(xs) >= board[0] - 1e-4
    assert max(xs) <= board[2] + 1e-4
    assert min(ys) >= board[1] - 1e-4
    assert max(ys) <= board[3] + 1e-4
    # No new vertical stroke along the panel edge — the outline just stops.
    assert not any(
        abs(start[0] - end[0]) < 1e-4 and abs(start[0] - board[0]) < 1e-4
        for start, end in segments
    )
    tops = [
        segment
        for segment in segments
        if abs(segment[0][1] - segment[1][1]) < 1e-4 and abs(segment[0][1] - 17.0) < 1e-4
    ]
    assert len(tops) == 1
    assert abs(min(tops[0][0][0], tops[0][1][0]) - board[0]) < 1e-4


def test_an_outline_fully_behind_the_board_draws_nothing() -> None:
    assert ring_segments((0.0, 0.0, 20.0, 20.0), (40.0, 0.0, 400.0, 300.0), pad=3.0) == []


def test_an_outline_inside_the_board_keeps_all_four_sides() -> None:
    segments = ring_segments((50.0, 50.0, 150.0, 120.0), (0.0, 0.0, 400.0, 300.0), pad=3.0)
    assert len(segments) == 4
    assert rect_contains((0.0, 0.0, 400.0, 300.0), (47.0, 47.0, 153.0, 123.0))
