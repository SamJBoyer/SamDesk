"""Canvas wheel-scroll is locked unless the cursor is on empty editor grid."""

from __future__ import annotations

from pathlib import Path

import dearpygui.dearpygui as dpg
import pytest
from megadesk_contracts.testing import CanvasHarness

from engine.display_engine import (
    EDITOR_HOST_TAG,
    SIDEBAR_TAG,
    SUPERVISOR_PANEL_TAG,
    VOICE_DECK_PANEL_TAG,
    is_plain_canvas_hovered,
)

pytestmark = pytest.mark.canvas


def _alias(tag: object) -> str:
    try:
        return str(dpg.get_item_alias(tag) or tag)
    except Exception:
        return str(tag)


def _host_locks_wheel() -> bool:
    return bool(dpg.get_item_configuration(EDITOR_HOST_TAG)["no_scroll_with_mouse"])


def _point_cursor(monkeypatch, *, mouse: tuple[float, float], rects: dict[str, tuple[tuple[float, float], tuple[float, float]]]) -> None:
    monkeypatch.setattr(dpg, "get_mouse_pos", lambda local=False: list(mouse))

    def rect_min(tag):
        box = rects.get(_alias(tag))
        return list(box[0]) if box is not None else [0.0, 0.0]

    def rect_max(tag):
        box = rects.get(_alias(tag))
        return list(box[1]) if box is not None else [0.0, 0.0]

    monkeypatch.setattr(dpg, "get_item_rect_min", rect_min)
    monkeypatch.setattr(dpg, "get_item_rect_max", rect_max)
    monkeypatch.setattr(dpg, "is_item_shown", lambda tag: dpg.does_item_exist(tag))


def test_editor_host_starts_with_wheel_scroll_locked(harness) -> None:
    assert _host_locks_wheel()
    assert is_plain_canvas_hovered(harness.engine) is False


def test_empty_editor_unlocks_canvas_wheel_scroll(harness, monkeypatch) -> None:
    _point_cursor(
        monkeypatch,
        mouse=(400.0, 300.0),
        rects={
            EDITOR_HOST_TAG: ((240.0, 32.0), (900.0, 640.0)),
        },
    )
    harness.engine.apply_canvas_wheel_lock()
    assert is_plain_canvas_hovered(harness.engine) is True
    assert _host_locks_wheel() is False


def test_cursor_on_a_node_locks_canvas_wheel_scroll(harness, monkeypatch) -> None:
    driver = harness.drop("notepad")
    node = driver.tag_prefix
    content = driver.content_tag
    node_lo = dpg.get_item_rect_min(node)
    node_hi = dpg.get_item_rect_max(node)
    assert node_hi[0] > node_lo[0] and node_hi[1] > node_lo[1]
    _point_cursor(
        monkeypatch,
        mouse=(320.0, 220.0),
        rects={
            EDITOR_HOST_TAG: ((240.0, 32.0), (900.0, 640.0)),
            node: ((280.0, 180.0), (520.0, 360.0)),
            content: ((288.0, 210.0), (512.0, 352.0)),
        },
    )
    harness.engine.apply_canvas_wheel_lock()
    assert is_plain_canvas_hovered(harness.engine) is False
    assert _host_locks_wheel() is True


def test_cursor_on_catalog_or_voicedeck_locks_canvas_wheel_scroll(
    harness, monkeypatch
) -> None:
    editor = {EDITOR_HOST_TAG: ((240.0, 32.0), (900.0, 640.0))}
    _point_cursor(
        monkeypatch,
        mouse=(80.0, 200.0),
        rects={
            **editor,
            SIDEBAR_TAG: ((0.0, 32.0), (240.0, 640.0)),
        },
    )
    harness.engine.apply_canvas_wheel_lock()
    assert is_plain_canvas_hovered(harness.engine) is False
    assert _host_locks_wheel() is True

    _point_cursor(
        monkeypatch,
        mouse=(400.0, 720.0),
        rects={
            **editor,
            VOICE_DECK_PANEL_TAG: ((0.0, 660.0), (1280.0, 800.0)),
        },
    )
    harness.engine.apply_canvas_wheel_lock()
    assert is_plain_canvas_hovered(harness.engine) is False
    assert _host_locks_wheel() is True


def test_cursor_on_supervisor_panel_locks_canvas_wheel_scroll(
    tmp_path: Path, artifacts_dir: Path, fast_polling: None, monkeypatch
) -> None:
    from megadesk_contracts import frame_pump

    frame_pump.reset()
    canvas = CanvasHarness(
        graph_path=tmp_path / "graph.json",
        artifacts_dir=artifacts_dir,
        supervisor_panel=True,
    )
    canvas.boot()
    try:
        _point_cursor(
            monkeypatch,
            mouse=(1100.0, 240.0),
            rects={
                EDITOR_HOST_TAG: ((240.0, 32.0), (900.0, 640.0)),
                SUPERVISOR_PANEL_TAG: ((920.0, 32.0), (1280.0, 640.0)),
            },
        )
        canvas.engine.apply_canvas_wheel_lock()
        assert is_plain_canvas_hovered(canvas.engine) is False
        assert _host_locks_wheel() is True
    finally:
        canvas.shutdown()
        frame_pump.reset()
