"""Box-selection geometry. No viewport — the overlap rule is pure."""

from engine.node_select import nodes_in_box, normalize_box, rects_overlap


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
