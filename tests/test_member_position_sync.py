"""Idle snap must not fight a live node-editor drag."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from samdesk_canvas.board.display_engine import DisplayEngine


def _member(position=(0.0, 0.0), tag="samdesk::m-1"):
    return SimpleNamespace(
        position=list(position),
        _node_tag=tag,
        hosted_tag=lambda t=tag: t,
    )


def _engine(monkeypatch, *, display, active=False, mouse_down=False):
    import samdesk_canvas.board.display_engine as de

    monkeypatch.setattr(de.dpg, "does_item_exist", lambda tag: True)
    monkeypatch.setattr(de.dpg, "get_item_pos", lambda tag: list(display))
    monkeypatch.setattr(de.dpg, "is_item_active", lambda tag: active)
    monkeypatch.setattr(de.dpg, "is_mouse_button_down", lambda btn: mouse_down)
    engine = DisplayEngine(MagicMock())
    engine.apply_member_view = MagicMock()
    return engine


def test_unmoved_node_is_left_alone(monkeypatch):
    engine = _engine(monkeypatch, display=(0.0, 0.0))
    member = _member((0.0, 0.0))

    engine._sync_member_world_position(member)

    engine.apply_member_view.assert_not_called()
    assert member.position == [0.0, 0.0]


def test_live_drag_does_not_write_snapped_pose_back(monkeypatch):
    display = (80.4, 40.6)
    engine = _engine(monkeypatch, display=display, active=False, mouse_down=True)
    member = _member()

    engine._sync_member_world_position(member)

    engine.apply_member_view.assert_not_called()
    assert member.position == [80.4, 40.6]


def test_sliding_display_is_treated_as_a_live_drag(monkeypatch):
    engine = _engine(monkeypatch, display=(80.0, 40.0), active=False, mouse_down=False)
    member = _member()
    engine._last_node_display[member._node_tag] = (10.0, 10.0)

    engine._sync_member_world_position(member)

    engine.apply_member_view.assert_not_called()
    assert member.position == [80.0, 40.0]


def test_idle_move_snaps_and_applies(monkeypatch):
    display = (80.4, 40.6)
    engine = _engine(monkeypatch, display=display, active=False, mouse_down=False)
    member = _member()
    engine._last_node_display[member._node_tag] = display

    engine._sync_member_world_position(member)

    engine.apply_member_view.assert_called_once_with(member)
    assert member.position == [80.0, 41.0]
