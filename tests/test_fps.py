"""FPS monitor: one log a second, and an alert when a frame is dropped.

No display. The canvas test that the top panel shows the number lives in
``test_engine.py``.
"""

from __future__ import annotations

import logging

from megadesk_engine.fps import FpsMonitor, target_hz


def test_logs_fps_once_per_second(caplog) -> None:
    mon = FpsMonitor()
    with caplog.at_level(logging.INFO, logger="megadesk.engine"):
        for _ in range(59):
            mon.sample(1 / 60)
        assert mon.fps == 0
        assert caplog.records == []
        mon.sample(1 / 60)
        assert mon.fps == 60
        assert [r.message for r in caplog.records] == ["fps 60"]
        for _ in range(60):
            mon.sample(1 / 60)
    assert mon.fps == 60
    assert [r.message for r in caplog.records] == ["fps 60", "fps 60"]


def test_a_late_frame_alerts_once_until_the_next_second(caplog) -> None:
    mon = FpsMonitor()
    with caplog.at_level(logging.INFO, logger="megadesk.engine"):
        mon.sample(0.02)
        assert mon.alert is False
        mon.sample(0.05)
        mon.sample(0.05)
    assert mon.alert is True
    alerts = [r.message for r in caplog.records if r.levelno >= logging.WARNING]
    assert alerts == ["alert: dropped 2 frames"]


def test_a_clean_second_clears_the_alert(caplog) -> None:
    mon = FpsMonitor()
    with caplog.at_level(logging.WARNING, logger="megadesk.engine"):
        mon.sample(0.05)
        assert mon.alert is True
        # Finish the second that contained the drop, then a clean one.
        for _ in range(48):
            mon.sample(0.02)
        assert mon.alert is True
        for _ in range(50):
            mon.sample(0.02)
    assert mon.alert is False
    assert len(caplog.records) == 1


def test_the_next_second_can_alert_again(caplog) -> None:
    mon = FpsMonitor()
    with caplog.at_level(logging.WARNING, logger="megadesk.engine"):
        mon.sample(0.05)
        for _ in range(48):
            mon.sample(0.02)
        mon.sample(0.05)
    alerts = [r.message for r in caplog.records if r.levelno >= logging.WARNING]
    assert alerts == ["alert: dropped 2 frames", "alert: dropped 2 frames"]


def test_one_missed_refresh_is_a_single_frame(caplog) -> None:
    mon = FpsMonitor()
    with caplog.at_level(logging.WARNING, logger="megadesk.engine"):
        mon.sample(2 / 60)
    assert caplog.records[-1].message == "alert: dropped 1 frame"


def test_a_slower_pace_widens_the_budget(caplog) -> None:
    mon = FpsMonitor(target_hz=30)
    with caplog.at_level(logging.WARNING, logger="megadesk.engine"):
        mon.sample(0.04)
        assert mon.alert is False
        assert caplog.records == []
        mon.sample(0.08)
    assert mon.alert is True
    assert caplog.records[-1].message == "alert: dropped 1 frame"


def test_target_hz_follows_the_frame_pace() -> None:
    assert target_hz(0) == 60
    assert target_hz(-1) == 60
    assert target_hz(1 / 30) == 30


def test_a_negative_interval_does_not_alert(caplog) -> None:
    mon = FpsMonitor()
    with caplog.at_level(logging.WARNING, logger="megadesk.engine"):
        mon.sample(-1)
    assert mon.alert is False
    assert caplog.records == []
