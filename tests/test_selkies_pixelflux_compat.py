"""Selkies capture needs pixelflux.SOFTWARE_ENCODERS; older 2.1 wheels omit it."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

SHIM_PATH = Path(__file__).resolve().parents[1] / "source" / "docker" / "selkies_pixelflux_compat.py"


def _load_shim():
    spec = importlib.util.spec_from_file_location("selkies_pixelflux_compat", SHIM_PATH)
    assert spec is not None and spec.loader is not None
    sys.modules.pop("selkies_pixelflux_compat", None)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_shim_aliases_h264_encoder_string(monkeypatch) -> None:
    fake = SimpleNamespace(SOFTWARE_H264_ENCODER="x264")
    monkeypatch.setitem(__import__("sys").modules, "pixelflux", fake)
    shim = _load_shim()
    shim._patch_pixelflux()
    assert fake.SOFTWARE_ENCODERS == {"h264": "x264"}


def test_shim_leaves_native_software_encoders_alone(monkeypatch) -> None:
    native = {"h264": "openh264", "jpeg": "jpeg"}
    fake = SimpleNamespace(SOFTWARE_ENCODERS=native, SOFTWARE_H264_ENCODER="x264")
    monkeypatch.setitem(__import__("sys").modules, "pixelflux", fake)
    shim = _load_shim()
    shim._patch_pixelflux()
    assert fake.SOFTWARE_ENCODERS is native
