"""Nodes magnetize to each other on X and Y when a drag settles."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from samdesk_canvas.board.display_engine import (
    NODE_SNAP_PX,
    DisplayEngine,
    magnet_delta,
    node_snap_threshold,
)


def test_threshold_is_a_fixed_screen_distance() -> None:
    assert node_snap_threshold(1.0) == NODE_SNAP_PX
    assert node_snap_threshold(2.0) == NODE_SNAP_PX / 2
    assert node_snap_threshold(0.0) == NODE_SNAP_PX


def test_axes_snap_independently_to_the_nearest_edge() -> None:
    peer = (0.0, 0.0, 100.0, 40.0)
    # Left edge is 4px past the peer's right edge; top is far from the peer.
    dx, dy, snapped_x, snapped_y = magnet_delta([(104.0, 80.0, 40.0, 30.0)], [peer], 8.0)

    assert dx == -4.0
    assert snapped_x
    assert dy == 0.0
    assert not snapped_y


def test_centers_win_when_they_are_closer_than_the_edges() -> None:
    # Peer center is 50. Mover center is 54. Edge deltas are much larger.
    dx, dy, snapped_x, snapped_y = magnet_delta(
        [(44.0, 0.0, 20.0, 10.0)], [(0.0, 80.0, 100.0, 10.0)], 8.0
    )

    assert dx == -4.0
    assert snapped_x
    assert not snapped_y


def test_a_gap_past_the_threshold_does_not_magnetize() -> None:
    dx, dy, snapped_x, snapped_y = magnet_delta(
        [(100.0 + NODE_SNAP_PX + 0.5, 40.0, 10.0, 10.0)],
        [(0.0, 0.0, 100.0, 10.0)],
        NODE_SNAP_PX,
    )

    assert (dx, dy, snapped_x, snapped_y) == (0.0, 0.0, False, False)


def test_the_threshold_itself_still_magnetizes() -> None:
    dx, _dy, snapped_x, _snapped_y = magnet_delta(
        [(100.0 + NODE_SNAP_PX, 0.0, 10.0, 10.0)],
        [(0.0, 0.0, 100.0, 10.0)],
        NODE_SNAP_PX,
    )

    assert snapped_x
    assert dx == -NODE_SNAP_PX


def test_y_aligns_without_pulling_x() -> None:
    dx, dy, snapped_x, snapped_y = magnet_delta(
        [(80.0, 5.0, 10.0, 10.0)], [(0.0, 0.0, 10.0, 40.0)], 8.0
    )

    assert not snapped_x
    assert snapped_y
    assert dy == -5.0


def test_a_group_keeps_one_shift_toward_the_closest_peer() -> None:
    peer = (0.0, 0.0, 100.0, 10.0)
    # 4px and 8px past the peer's right edge. The nearer gap wins for both.
    dx, dy, snapped_x, snapped_y = magnet_delta(
        [(104.0, 40.0, 30.0, 20.0), (108.0, 90.0, 30.0, 20.0)],
        [peer],
        8.0,
    )

    assert dx == -4.0
    assert snapped_x
    assert not snapped_y


def _node(position, tag, width=40.0, height=40.0):
    return SimpleNamespace(
        position=list(position),
        _node_tag=tag,
        member_id=tag,
        width=width,
        height=height,
        hosted_tag=lambda t=tag: t,
        is_hosted=lambda: True,
    )


def _engine(monkeypatch, displays, *, mouse_down=False):
    import samdesk_canvas.board.display_engine as de

    mouse = {"down": mouse_down}

    def item_pos(tag):
        return list(displays[tag])

    monkeypatch.setattr(de.dpg, "does_item_exist", lambda tag: True)
    monkeypatch.setattr(de.dpg, "get_item_pos", item_pos)
    monkeypatch.setattr(de.dpg, "is_item_active", lambda tag: False)
    monkeypatch.setattr(de.dpg, "is_mouse_button_down", lambda btn: mouse["down"])
    engine = DisplayEngine(MagicMock())
    engine.apply_member_view = MagicMock()
    engine._sync_ref_node = lambda: None
    engine._extend_drag_selection = lambda: None
    engine._draw_selection_rings = lambda: None
    engine._draw_nickname_labels = lambda: None
    engine._sync_canvas_selection = lambda: None
    return engine, mouse


def test_an_idle_move_snaps_x_and_grid_snaps_y(monkeypatch) -> None:
    peer = _node((0.0, 0.0), "peer", width=100.0, height=40.0)
    mover = _node((0.0, 0.0), "mover")
    displays = {"mover": [104.4, 30.6], "peer": [0.0, 0.0]}
    engine, _mouse = _engine(monkeypatch, displays)
    engine.model.members = {"peer": peer, "mover": mover}

    engine._sync_member_world_position(mover)

    engine.apply_member_view.assert_called_once_with(mover)
    assert mover.position == [100.0, 31.0]


def test_a_far_node_only_grid_snaps(monkeypatch) -> None:
    peer = _node((0.0, 0.0), "peer", width=100.0, height=40.0)
    mover = _node((0.0, 0.0), "mover")
    displays = {"mover": [130.4, 30.6], "peer": [0.0, 0.0]}
    engine, _mouse = _engine(monkeypatch, displays)
    engine.model.members = {"peer": peer, "mover": mover}

    engine._sync_member_world_position(mover)

    assert mover.position == [130.0, 31.0]


def test_a_live_drag_does_not_magnetize(monkeypatch) -> None:
    peer = _node((0.0, 0.0), "peer", width=100.0, height=40.0)
    mover = _node((0.0, 0.0), "mover")
    displays = {"mover": [104.4, 30.6], "peer": [0.0, 0.0]}
    engine, _mouse = _engine(monkeypatch, displays, mouse_down=True)
    engine.model.members = {"peer": peer, "mover": mover}

    engine._sync_member_world_position(mover)

    engine.apply_member_view.assert_not_called()
    assert mover.position == [104.4, 30.6]


def test_releasing_a_drag_snaps_to_the_peer(monkeypatch) -> None:
    peer = _node((0.0, 0.0), "peer", width=100.0, height=40.0)
    mover = _node((0.0, 0.0), "mover")
    displays = {"mover": [104.0, 20.0], "peer": [0.0, 0.0]}
    engine, mouse = _engine(monkeypatch, displays, mouse_down=True)
    engine.model.members = {"peer": peer, "mover": mover}

    engine._sync_member_world_position(mover)
    assert mover.position == [104.0, 20.0]
    engine.apply_member_view.assert_not_called()

    mouse["down"] = False
    engine._sync_member_world_position(mover)

    assert mover.position == [100.0, 20.0]
    engine.apply_member_view.assert_called_once_with(mover)


def test_a_click_does_not_magnetize_a_resting_node(monkeypatch) -> None:
    peer = _node((0.0, 10.0), "peer", width=40.0, height=40.0)
    mover = _node((4.0, 10.0), "mover")
    displays = {"mover": [4.0, 10.0], "peer": [0.0, 10.0]}
    engine, mouse = _engine(monkeypatch, displays, mouse_down=True)
    engine.model.members = {"peer": peer, "mover": mover}

    engine.sync_members()
    mouse["down"] = False
    engine.sync_members()

    assert mover.position == [4.0, 10.0]
    engine.apply_member_view.assert_not_called()


def test_a_group_release_keeps_spacing_and_shares_the_magnet(monkeypatch) -> None:
    peer = _node((0.0, 0.0), "peer", width=100.0, height=10.0)
    left = _node((0.0, 0.0), "left", width=30.0, height=20.0)
    right = _node((0.0, 0.0), "right", width=30.0, height=20.0)
    displays = {
        "peer": [0.0, 0.0],
        "left": [104.0, 40.0],
        "right": [108.0, 90.0],
    }
    engine, _mouse = _engine(monkeypatch, displays)
    engine.model.members = {"peer": peer, "left": left, "right": right}

    engine.sync_members()

    assert left.position == [100.0, 40.0]
    assert right.position == [104.0, 90.0]


def test_two_movers_do_not_snap_to_each_other(monkeypatch) -> None:
    left = _node((0.0, 0.0), "left")
    right = _node((0.0, 0.0), "right")
    displays = {"left": [10.0, 10.0], "right": [14.0, 80.0]}
    engine, _mouse = _engine(monkeypatch, displays)
    engine.model.members = {"left": left, "right": right}

    engine.sync_members()

    assert left.position == [10.0, 10.0]
    assert right.position == [14.0, 80.0]


def test_zoom_shrinks_the_world_distance_that_magnetizes(monkeypatch) -> None:
    peer = _node((0.0, 0.0), "peer", width=20.0, height=20.0)
    mover = _node((0.0, 0.0), "mover", width=20.0, height=20.0)
    # 6 screen px at zoom 2 is 3 world units, inside the 8px magnet.
    displays = {"peer": [0.0, 0.0], "mover": [6.0, 30.0]}
    engine, _mouse = _engine(monkeypatch, displays)
    engine.zoom = 2.0
    engine.model.members = {"peer": peer, "mover": mover}

    engine._sync_member_world_position(mover)

    assert mover.position[0] == 0.0
    assert mover.position[1] == 15.0
