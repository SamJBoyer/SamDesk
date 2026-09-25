"""Display fill helpers (Xvfb / Selkies)."""

from __future__ import annotations

import os
from unittest import mock

from megadesk_engine import display

XDPYINFO = """
name of display:    :99
version number:    11.0
vendor string:    The X.Org Foundation
screen #0:
  dimensions:    1920x1080 pixels
  resolution:    96x96 dots per inch
"""


def test_parse_screen_spec_reads_wxh_and_depth() -> None:
    assert display.parse_screen_spec("1920x1080x24") == (1920, 1080)
    assert display.parse_screen_spec("1280x720") == (1280, 720)


def test_parse_screen_spec_rejects_junk() -> None:
    try:
        display.parse_screen_spec("fullscreen")
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_parse_xdpyinfo_reads_the_first_screen() -> None:
    assert display.parse_xdpyinfo(XDPYINFO) == (1920, 1080)
    assert display.parse_xdpyinfo("no screens") is None


def test_viewport_size_prefers_live_display() -> None:
    with mock.patch("megadesk_engine.display.read_display_size", return_value=(2560, 1440)):
        assert display.viewport_size() == (2560, 1440)


def test_viewport_size_falls_back_to_megadesk_screen(monkeypatch) -> None:
    monkeypatch.setenv("MEGADESK_SCREEN", "1280x720x24")
    with mock.patch("megadesk_engine.display.read_display_size", return_value=None):
        assert display.viewport_size() == (1280, 720)


def test_fill_display_env(monkeypatch) -> None:
    monkeypatch.setenv("MEGADESK_FILL_DISPLAY", "true")
    with mock.patch("megadesk_engine.display.read_display_size", return_value=None):
        assert display.should_fill_display() is True
    monkeypatch.setenv("MEGADESK_FILL_DISPLAY", "0")
    with mock.patch("megadesk_engine.display.read_display_size", return_value=(1920, 1080)):
        assert display.should_fill_display() is False


def test_undecorated_viewport_implies_fill(monkeypatch) -> None:
    monkeypatch.setenv("MEGADESK_FILL_DISPLAY", "")
    monkeypatch.setenv("MEGADESK_VIEWPORT_DECORATED", "0")
    with mock.patch("megadesk_engine.display.read_display_size", return_value=None):
        assert display.should_fill_display() is True
