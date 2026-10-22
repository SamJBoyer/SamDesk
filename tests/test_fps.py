"""FPS monitor: one report line a second, and an alert when a frame is dropped.

The report is a file under ``metrics/perf/``, not a session-log record. The
canvas test that the top panel shows the number lives in ``test_engine.py``.
"""

from __future__ import annotations

import logging
from pathlib import Path

from samdesk_engine.fps import FpsMonitor, fps_report_path, target_hz


def _messages(path: Path) -> list[str]:
    if not path.is_file():
        return []
    messages: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        _stamp, _sep, message = line.partition(" ")
        messages.append(message or line)
    return messages


def test_logs_fps_once_per_second(tmp_path: Path) -> None:
    report = tmp_path / "fps.log"
    mon = FpsMonitor(report_path=report)
    for _ in range(59):
        mon.sample(1 / 60)
    assert mon.fps == 0
    assert _messages(report) == []
    mon.sample(1 / 60)
    assert mon.fps == 60
    assert _messages(report) == ["fps 60"]
    for _ in range(60):
        mon.sample(1 / 60)
    assert mon.fps == 60
    assert _messages(report) == ["fps 60", "fps 60"]


def test_a_late_frame_alerts_once_until_the_next_second(tmp_path: Path) -> None:
    report = tmp_path / "fps.log"
    mon = FpsMonitor(report_path=report)
    mon.sample(0.02)
    assert mon.alert is False
    mon.sample(0.05)
    mon.sample(0.05)
    assert mon.alert is True
    alerts = [message for message in _messages(report) if message.startswith("alert:")]
    assert alerts == ["alert: dropped 2 frames"]


def test_a_clean_second_clears_the_alert(tmp_path: Path) -> None:
    report = tmp_path / "fps.log"
    mon = FpsMonitor(report_path=report)
    mon.sample(0.05)
    assert mon.alert is True
    # Finish the second that contained the drop, then a clean one.
    for _ in range(48):
        mon.sample(0.02)
    assert mon.alert is True
    for _ in range(50):
        mon.sample(0.02)
    assert mon.alert is False
    alerts = [message for message in _messages(report) if message.startswith("alert:")]
    assert alerts == ["alert: dropped 2 frames"]


def test_the_next_second_can_alert_again(tmp_path: Path) -> None:
    report = tmp_path / "fps.log"
    mon = FpsMonitor(report_path=report)
    mon.sample(0.05)
    for _ in range(48):
        mon.sample(0.02)
    mon.sample(0.05)
    alerts = [message for message in _messages(report) if message.startswith("alert:")]
    assert alerts == ["alert: dropped 2 frames", "alert: dropped 2 frames"]


def test_one_missed_refresh_is_a_single_frame(tmp_path: Path) -> None:
    report = tmp_path / "fps.log"
    mon = FpsMonitor(report_path=report)
    mon.sample(2 / 60)
    assert _messages(report)[-1] == "alert: dropped 1 frame"


def test_a_slower_pace_widens_the_budget(tmp_path: Path) -> None:
    report = tmp_path / "fps.log"
    mon = FpsMonitor(target_hz=30, report_path=report)
    mon.sample(0.04)
    assert mon.alert is False
    assert _messages(report) == []
    mon.sample(0.08)
    assert mon.alert is True
    assert _messages(report)[-1] == "alert: dropped 1 frame"


def test_target_hz_follows_the_frame_pace() -> None:
    assert target_hz(0) == 60
    assert target_hz(-1) == 60
    assert target_hz(1 / 30) == 30


def test_a_negative_interval_does_not_alert(tmp_path: Path) -> None:
    report = tmp_path / "fps.log"
    mon = FpsMonitor(report_path=report)
    mon.sample(-1)
    assert mon.alert is False
    assert _messages(report) == []


def test_the_report_stays_out_of_the_log(caplog, tmp_path: Path) -> None:
    report = tmp_path / "fps.log"
    mon = FpsMonitor(report_path=report)
    with caplog.at_level(logging.DEBUG):
        for _ in range(60):
            mon.sample(1 / 60)
        mon.sample(0.05)
    assert caplog.records == []
    text = report.read_text(encoding="utf-8")
    assert "fps 60" in text
    assert "alert: dropped" in text


def test_a_long_report_keeps_the_newest_half(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("samdesk_engine.fps.FPS_LOG_MAX_BYTES", 600)
    report = tmp_path / "fps.log"
    mon = FpsMonitor(report_path=report)
    for i in range(8):
        mon._write(f"mark {i:04d}")
    assert _messages(report) == [f"mark {i:04d}" for i in range(8)]
    for i in range(8, 40):
        mon._write(f"mark {i:04d}")
    text = report.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert "mark 0000" not in text
    assert lines[-1].endswith("mark 0039")
    assert len(lines) >= 3
    assert report.stat().st_size <= 600
    for line in lines:
        stamp, _, message = line.partition(" ")
        assert stamp.startswith("20")
        assert message.startswith("mark ")
    assert not report.with_name("fps.log.tmp").exists()


def test_the_default_report_is_metrics_perf(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SAMDESK_LOGS_ROOT", str(tmp_path / "metrics"))
    mon = FpsMonitor()
    mon.sample(1.0)
    path = fps_report_path()
    assert path == (tmp_path / "metrics" / "perf" / "fps.log").resolve()
    assert path.is_file()
    assert "fps " in path.read_text(encoding="utf-8")
