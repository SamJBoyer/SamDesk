"""Ctrl+S saves the open graph. A plain S does not."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest

from samdesk_canvas.hotkeys import SAVE_WHISPER, dispatch
from samdesk_canvas.panels.status import KEYMAP


def test_keymap_names_ctrl_s() -> None:
    assert SAVE_WHISPER in KEYMAP
    assert SAVE_WHISPER == "ctrl+s save"


def test_plain_s_does_not_save(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(dpg, "is_key_down", lambda key: False)

    assert dispatch(dpg.mvKey_S, lambda: calls.append("save")) is False
    assert calls == []


def test_ctrl_s_saves(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(dpg, "is_key_down", lambda key: key == dpg.mvKey_LControl)

    assert dispatch(dpg.mvKey_S, lambda: calls.append("save")) is True
    assert calls == ["save"]


def test_right_ctrl_s_saves(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(dpg, "is_key_down", lambda key: key == dpg.mvKey_RControl)

    assert dispatch(dpg.mvKey_S, lambda: calls.append("save")) is True
    assert calls == ["save"]


def test_ctrl_with_another_key_does_not_save(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(dpg, "is_key_down", lambda key: key == dpg.mvKey_LControl)

    assert dispatch(dpg.mvKey_Delete, lambda: calls.append("save")) is False
    assert calls == []
