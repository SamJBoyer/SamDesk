"""SamDesk Engine: dock layout, slot rules, and the frame it owns.

The unit tests need no display. The ``canvas`` tests boot a real engine with
probe panels in every slot and drive it with ``step()``.
"""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from samdesk_contracts import pubsub
from samdesk_ui import frame_pump
from samdesk_ui.panel import BOTTOM, CENTER, LEFT, RIGHT, TOP, Panel
from samdesk_canvas.testing import invoke_callback
from samdesk_engine import VIEW_MENU, Engine
from samdesk_engine.display import editor_host_height
from samdesk_engine.dock import (
    COLLAPSED_PANEL_WIDTH,
    ENGINE_MENU_BAR,
    MIN_CENTER_WIDTH,
    PANE_GAP,
    WINDOW_PAD,
    dock_layout,
)
from samdesk_engine.engine import MAX_FRAME_DT
from samdesk_engine.fps import FPS_TAG, fps_report_path


class Probe(Panel):
    """Records every hook the engine calls."""

    def __init__(
        self,
        panel_id: str,
        slot: str,
        *,
        size: int = 0,
        collapsible: bool = False,
        tag: str | None = None,
        log: list | None = None,
    ) -> None:
        super().__init__()
        self.panel_id = panel_id
        self.slot = slot
        self.tag = f"probe::{panel_id}" if tag is None else tag
        self.title = panel_id
        self.size = size
        self.collapsible = collapsible
        self.log = log if log is not None else []
        self.frames: list[float] = []
        self.sizes: list[tuple[int, int]] = []
        self.heard: list[dict] = []

    def attach(self, host) -> None:
        super().attach(host)
        self.log.append(("attach", self.panel_id))

    def build_menus(self) -> None:
        self.log.append(("menus", self.panel_id))

    def build(self, parent: str) -> None:
        self.log.append(("build", self.panel_id))
        dpg.add_text(self.panel_id, parent=parent, tag=f"{self.tag}::text")
        self.subscribe("PROBE", self.heard.append)

    def ready(self) -> None:
        self.log.append(("ready", self.panel_id))

    def on_frame(self, dt: float) -> None:
        self.frames.append(dt)

    def on_resize(self, width: int, height: int) -> None:
        self.sizes.append((width, height))

    def shutdown(self) -> None:
        self.log.append(("shutdown", self.panel_id))


@pytest.fixture(autouse=True)
def _clean_globals():
    frame_pump.reset()
    pubsub.bind_pubsub(None)
    yield
    frame_pump.reset()
    pubsub.bind_pubsub(None)


def _engine(panels, **kwargs) -> Engine:
    kwargs.setdefault("width", 800)
    kwargs.setdefault("height", 600)
    kwargs.setdefault("viewport_pos", (0, 0))
    kwargs.setdefault("fill_display", False)
    kwargs.setdefault("frame_pace_ms", 0)
    return Engine(panels, **kwargs)


def _width(tag: str) -> int:
    return int(dpg.get_item_configuration(tag).get("width") or 0)


def _client_width() -> int:
    """What ``relayout`` splits: decorations can make it less than the asked width."""
    return int(dpg.get_viewport_client_width() or 800)


def _labels(tag: str) -> list[str]:
    return [
        str(dpg.get_item_label(child) or "")
        for child in dpg.get_item_children(tag, slot=1) or []
    ]


# --- dock layout ---


def test_dock_splits_the_row_between_both_sides() -> None:
    layout = dock_layout(1280, 800, left=196, right=300)
    assert layout.left == 196
    assert layout.right == 300
    assert layout.center == 1280 - 196 - 300 - WINDOW_PAD - 2 * PANE_GAP
    assert layout.row == editor_host_height(800)


def test_dock_without_a_right_panel_gives_the_center_its_width() -> None:
    layout = dock_layout(1280, 800, left=196, right=None)
    assert layout.right == 0
    assert layout.center == 1280 - 196 - WINDOW_PAD - PANE_GAP


def test_dock_center_never_collapses() -> None:
    assert dock_layout(300, 400, left=196, right=300).center == MIN_CENTER_WIDTH


# --- slot rules ---


@pytest.mark.parametrize(
    "panels, message",
    [
        ([Probe("", CENTER)], "no panel_id"),
        ([Probe("a", CENTER), Probe("a", LEFT)], "share the id"),
        ([Probe("a", "middle")], "unknown slot"),
        ([Probe("a", CENTER), Probe("b", CENTER)], "both want"),
        ([Probe("a", CENTER, tag="")], "no tag"),
        ([Probe("a", TOP, collapsible=True)], "only side slots collapse"),
    ],
)
def test_the_engine_refuses_a_bad_dock(panels, message) -> None:
    with pytest.raises(ValueError, match=message):
        Engine(panels)


def test_identity_lookups() -> None:
    left = Probe("catalog", LEFT, collapsible=True)
    center = Probe("canvas", CENTER)
    engine = Engine([left, center])
    assert engine.panel("canvas") is center
    assert engine.panel("missing") is None
    assert engine.slot(LEFT) is left
    assert engine.slot(RIGHT) is None
    assert engine.panels() == [left, center]
    assert engine.expanded("catalog") is True


def test_step_needs_boot_and_shutdown_before_boot_is_a_no_op() -> None:
    engine = Engine([Probe("canvas", CENTER)])
    with pytest.raises(RuntimeError):
        engine.step()
    engine.shutdown()


# --- frame_pump in engine-driven mode ---


def test_a_claimed_pump_ticks_only_when_told(monkeypatch) -> None:
    def no_dpg(*_a, **_k):
        raise AssertionError("a claimed pump must not arm a DPG frame callback")

    monkeypatch.setattr(dpg, "set_frame_callback", no_dpg)
    ticks: list[int] = []
    frame_pump.claim()
    frame_pump.register(lambda: ticks.append(1))
    assert ticks == []
    frame_pump.tick()
    frame_pump.tick()
    assert ticks == [1, 1]


def test_a_failing_pump_callback_is_logged_once(caplog) -> None:
    frame_pump.claim()
    healthy: list[int] = []

    def broken() -> None:
        raise RuntimeError("boom")

    frame_pump.register(broken)
    frame_pump.register(lambda: healthy.append(1))
    with caplog.at_level("ERROR", logger="samdesk.canvas"):
        for _ in range(3):
            frame_pump.tick()
    assert healthy == [1, 1, 1]
    matches = [
        record
        for record in caplog.records
        if "frame callback failed" in record.getMessage()
    ]
    assert len(matches) == 1


def test_reset_releases_the_claim() -> None:
    frame_pump.claim()
    assert frame_pump.claimed()
    frame_pump.reset()
    assert not frame_pump.claimed()


def test_run_sleeps_only_the_unused_frame_pace(monkeypatch) -> None:
    """A 33 ms pace is the interval from one frame start to the next."""
    engine = _engine([Probe("canvas", CENTER)], frame_pace_ms=33)
    clock = {"t": 1000.0}
    sleeps: list[float] = []
    frames = {"n": 0}

    def perf_counter() -> float:
        return clock["t"]

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock["t"] += seconds

    def step() -> bool:
        frames["n"] += 1
        # step() stamps the frame start, then spends 10 ms rendering.
        engine._last_tick = clock["t"]
        clock["t"] += 0.010
        return frames["n"] < 3

    monkeypatch.setattr("samdesk_engine.engine.time.perf_counter", perf_counter)
    monkeypatch.setattr("samdesk_engine.engine.time.sleep", sleep)
    monkeypatch.setattr(engine, "boot", lambda: None)
    monkeypatch.setattr(engine, "step", step)

    engine.run()

    assert frames["n"] == 3
    assert sleeps == [pytest.approx(0.023), pytest.approx(0.023)]


def test_run_does_not_sleep_when_the_frame_already_used_the_pace(monkeypatch) -> None:
    engine = _engine([Probe("canvas", CENTER)], frame_pace_ms=33)
    clock = {"t": 1000.0}
    sleeps: list[float] = []
    frames = {"n": 0}

    def step() -> bool:
        frames["n"] += 1
        engine._last_tick = clock["t"]
        clock["t"] += 0.040
        return frames["n"] < 2

    monkeypatch.setattr("samdesk_engine.engine.time.perf_counter", lambda: clock["t"])
    monkeypatch.setattr(
        "samdesk_engine.engine.time.sleep", lambda seconds: sleeps.append(seconds)
    )
    monkeypatch.setattr(engine, "boot", lambda: None)
    monkeypatch.setattr(engine, "step", step)

    engine.run()

    assert frames["n"] == 2
    assert sleeps == []


def test_run_without_a_pace_does_not_sleep(monkeypatch) -> None:
    engine = _engine([Probe("canvas", CENTER)], frame_pace_ms=0)
    frames = {"n": 0}
    sleeps: list[float] = []

    def step() -> bool:
        frames["n"] += 1
        engine._last_tick = 0.0
        return frames["n"] < 2

    monkeypatch.setattr("samdesk_engine.engine.time.sleep", lambda seconds: sleeps.append(seconds))
    monkeypatch.setattr(engine, "boot", lambda: None)
    monkeypatch.setattr(engine, "step", step)

    engine.run()

    assert sleeps == []


# --- a booted engine ---


@pytest.mark.canvas
def test_engine_boots_steps_and_shuts_down_every_panel() -> None:
    log: list[tuple[str, str]] = []
    panels = [
        Probe("top", TOP, log=log),
        Probe("left", LEFT, size=180, collapsible=True, log=log),
        Probe("center", CENTER, log=log),
        Probe("right", RIGHT, size=220, log=log),
        Probe("bottom", BOTTOM, log=log),
    ]
    center = panels[2]
    engine = _engine(panels)
    engine.boot()
    try:
        assert pubsub.current_pubsub() is engine.pubsub
        assert frame_pump.claimed()
        assert [phase for phase, _ in log] == (
            ["attach"] * 5 + ["menus"] * 5 + ["build"] * 5 + ["ready"] * 5
        )
        for panel in panels:
            assert dpg.does_item_exist(panel.tag)
            assert dpg.does_item_exist(f"{panel.tag}::text")
        assert center.sizes[-1][0] == (
            _client_width() - 180 - 220 - WINDOW_PAD - 2 * PANE_GAP
        )

        pumped: list[int] = []
        frame_pump.register(lambda: pumped.append(engine.frames))
        assert pubsub.publish("PROBE", {"n": "1"}) == 5
        assert all(panel.heard == [] for panel in panels)

        assert engine.step()
        assert all(panel.heard == [{"n": "1"}] for panel in panels)
        assert pumped == [0]

        for _ in range(3):
            assert engine.step()
        assert pumped == [0, 1, 2, 3]
        assert engine.frames == 4
        assert all(len(panel.frames) == 4 for panel in panels)
        assert all(0.0 <= dt <= MAX_FRAME_DT for dt in center.frames)
    finally:
        engine.shutdown()

    assert [pid for phase, pid in log if phase == "shutdown"] == [
        "bottom",
        "right",
        "center",
        "left",
        "top",
    ]
    assert pubsub.current_pubsub() is None
    assert not frame_pump.claimed()
    assert engine.pubsub.numsub("PROBE") == 0
    assert not engine.booted


@pytest.mark.canvas
def test_a_side_panel_collapses_to_a_rail_and_the_view_menu_lists_it() -> None:
    left = Probe("left", LEFT, size=180, collapsible=True)
    center = Probe("center", CENTER)
    engine = _engine([left, center], menus=("File", VIEW_MENU))
    engine.boot()
    try:
        assert _labels(ENGINE_MENU_BAR) == ["File", "View"]
        assert "Left" in _labels(engine.menu(VIEW_MENU))
        assert _labels(engine.menu("File"))[-1] == "Quit"
        assert _width(left.tag) == 180
        assert dpg.get_item_label(left.toggle_tag) == "left"

        invoke_callback(
            dpg.get_item_callback(left.toggle_tag), left.toggle_tag, None, None
        )
        assert engine.expanded("left") is False
        assert _width(left.tag) == COLLAPSED_PANEL_WIDTH
        assert dpg.get_item_configuration(left.body_tag).get("show") is False
        assert center.sizes[-1][0] == (
            _client_width() - COLLAPSED_PANEL_WIDTH - WINDOW_PAD - PANE_GAP
        )

        engine.toggle("left")
        assert engine.expanded("left") is True
        assert _width(left.tag) == 180
        assert dpg.get_item_configuration(left.body_tag).get("show", True) is not False
        assert engine.step()
    finally:
        engine.shutdown()


@pytest.mark.canvas
def test_the_top_panel_shows_fps_and_a_dropped_frame_alerts(monkeypatch, caplog) -> None:
    clock = {"t": 1000.0}
    monkeypatch.setattr("samdesk_engine.engine.time.perf_counter", lambda: clock["t"])
    top = Probe("top", TOP)
    engine = _engine([top, Probe("center", CENTER)])
    engine.boot()
    try:
        assert dpg.get_item_parent(FPS_TAG) == top.tag
        assert dpg.get_value(FPS_TAG) == "0 fps"
        assert engine.fps == 0
        with caplog.at_level("INFO", logger="samdesk.engine"):
            for _ in range(60):
                clock["t"] += 1 / 60
                assert engine.step()
            assert engine.fps == 60
            assert engine.fps_alert is False
            assert dpg.get_value(FPS_TAG) == "60 fps"
            report = fps_report_path().read_text(encoding="utf-8")
            assert "fps 60" in report
            assert "fps 60" not in caplog.text
            assert "alert:" not in caplog.text
            assert "alert:" not in report
            muted = dpg.get_item_configuration(FPS_TAG)["color"]
            assert muted[0] < 0.7

            top_state = dpg.get_item_state(top.tag)
            fps_state = dpg.get_item_state(FPS_TAG)
            left = top_state["pos"][0]
            right = left + top_state["rect_size"][0]
            top_y = top_state["pos"][1]
            bottom = top_y + top_state["rect_size"][1]
            assert fps_state["rect_min"][0] > (left + right) / 2
            assert fps_state["rect_max"][0] <= right + 1
            assert fps_state["rect_min"][1] >= top_y - 1
            assert fps_state["rect_max"][1] <= bottom + 1

            clock["t"] += 0.04
            assert engine.step()
        assert engine.fps_alert is True
        report = fps_report_path().read_text(encoding="utf-8")
        assert "alert: dropped 1 frame" in report
        assert "alert: dropped 1 frame" not in caplog.text
        assert dpg.get_item_configuration(FPS_TAG)["color"][0] > 0.9
    finally:
        engine.shutdown()


class _FrameBomb(Probe):
    """Raises from ``on_frame``: the first time, then the same type, then a new type."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.raises: list[Exception] = []

    def on_frame(self, dt: float) -> None:
        super().on_frame(dt)
        if self.raises:
            raise self.raises.pop(0)


@pytest.mark.canvas
def test_a_panel_whose_on_frame_raises_does_not_stop_the_frame_loop(caplog) -> None:
    """One panel's exception is logged once per panel + type; every frame still runs."""
    bomb = _FrameBomb("left", LEFT, size=180)
    bomb.raises = [RuntimeError("a"), RuntimeError("b"), ValueError("c")]
    center = Probe("center", CENTER)
    engine = _engine([bomb, center])
    engine.boot()
    try:
        with caplog.at_level("ERROR", logger="samdesk.engine"):
            for _ in range(4):
                assert engine.step() is True
        assert len(center.frames) == 4
        assert len(bomb.frames) == 4
        failures = [
            record
            for record in caplog.records
            if "on_frame failed" in record.getMessage()
        ]
        # RuntimeError twice (logged once), then ValueError.
        assert [record.exc_info[0] for record in failures] == [RuntimeError, ValueError]
        assert engine.frames == 4
    finally:
        engine.shutdown()


@pytest.mark.canvas
def test_dear_pygui_callbacks_run_inside_step_on_the_frame_thread() -> None:
    """Manual callback management: nothing DPG queues runs on its own thread."""
    import threading

    center = Probe("center", CENTER)
    engine = _engine([center])
    engine.boot()
    seen: list[tuple[int, int]] = []
    try:
        start = dpg.get_frame_count()
        dpg.set_frame_callback(
            start + 1, lambda *_: seen.append((threading.get_ident(), len(center.frames)))
        )
        for _ in range(4):
            engine.step()
        assert seen, "the frame callback never ran"
        thread, frames_before = seen[0]
        assert thread == threading.get_ident()
        # It ran inside a step, before that step's on_frame.
        assert frames_before < len(center.frames)
    finally:
        engine.shutdown()
