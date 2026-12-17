"""The boot plate on the X root, and the watcher that keeps it fitted."""

from __future__ import annotations

import ctypes
import importlib.util
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "samdesk_boot_splash", ROOT / "source" / "docker" / "splash.py"
)
splash = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(splash)


def _count(rgb: bytes, color: tuple[int, int, int]) -> int:
    needle = bytes(color)
    return sum(1 for i in range(0, len(rgb), 3) if rgb[i : i + 3] == needle)


def _centroid(rgb: bytes, width: int, color: tuple[int, int, int]) -> tuple[float, float]:
    needle = bytes(color)
    xs: list[int] = []
    ys: list[int] = []
    for i in range(0, len(rgb), 3):
        if rgb[i : i + 3] != needle:
            continue
        pixel = i // 3
        xs.append(pixel % width)
        ys.append(pixel // width)
    assert xs
    return sum(xs) / len(xs), sum(ys) / len(ys)


def test_plate_words_have_glyphs() -> None:
    for word in (splash.NAME, splash.STATE):
        assert word
        for char in word:
            assert char in splash._FONT


def test_plate_is_ink_and_names_samdesk_in_the_middle() -> None:
    width, height = 960, 540
    rgb = splash.render_splash(width, height)
    assert len(rgb) == width * height * 3
    assert rgb[:3] == bytes(splash.INK)
    for i in range(0, len(rgb), 3):
        assert rgb[i] or rgb[i + 1] or rgb[i + 2]
    assert _count(rgb, splash.PAPER) > 40
    assert _count(rgb, splash.SIGNAL) > 20
    assert _count(rgb, splash.MUTED) > 20
    name_x, name_y = _centroid(rgb, width, splash.PAPER)
    assert abs(name_x - width / 2) < width * 0.15
    assert abs(name_y - height / 2) < height * 0.2


def test_tiny_plate_stays_in_its_buffer() -> None:
    rgb = splash.render_splash(1, 1)
    assert rgb == bytes(splash.INK)


def test_closed_display_does_not_paint() -> None:
    splash._REPORTED = False
    assert splash.screen_size(":947") is None
    assert splash.paint_splash(":947") is None
    assert splash.window_is_mapped(":947") is None


def test_watch_repaints_only_when_the_screen_changes(monkeypatch) -> None:
    paints: list[str | None] = []
    sizes = [(10, 10), (20, 10)]
    mapped = iter((False, False, True))
    monkeypatch.setattr(splash.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        splash, "paint_splash", lambda display=None: paints.append(display) or (20, 10)
    )
    monkeypatch.setattr(splash, "screen_size", lambda display=None: sizes.pop(0))
    monkeypatch.setattr(splash, "window_is_mapped", lambda display=None: next(mapped))

    splash.watch_splash(":1", (10, 10))

    assert paints == [":1"]
    assert sizes == []


def test_watch_stops_when_the_window_check_cannot_tell(monkeypatch) -> None:
    paints: list[str] = []
    monkeypatch.setattr(splash.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(splash, "paint_splash", lambda display=None: paints.append("paint"))
    monkeypatch.setattr(splash, "window_is_mapped", lambda display=None: None)

    splash.watch_splash(":1", (10, 10))

    assert paints == []


class _XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.c_void_p),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
        ("obdata", ctypes.c_void_p),
    ]


def _grab(display: str) -> tuple[int, bytes]:
    """RGB bytes of the whole root.

    A one-pixel ``XGetImage`` away from the origin comes back black on this
    Xvfb, so the check reads the frame in one request.
    """
    size = splash.screen_size(display)
    assert size is not None
    width, height = size
    lib = splash._library()
    assert lib is not None
    lib.XGetImage.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_ulong,
        ctypes.c_int,
    ]
    lib.XGetImage.restype = ctypes.POINTER(_XImage)
    connection = splash._open(lib, display)
    assert connection
    try:
        screen = lib.XDefaultScreen(connection)
        root = lib.XRootWindow(connection, screen)
        image = lib.XGetImage(
            connection, root, 0, 0, width, height, ctypes.c_ulong(0xFFFFFFFF).value, 2
        )
        assert image
        info = image.contents
        assert info.data and info.bytes_per_line > 0 and info.bits_per_pixel > 0
        raw = ctypes.string_at(info.data, info.bytes_per_line * info.height)
        nbytes = max(info.bits_per_pixel // 8, 1)
        order = "little" if info.byte_order == 0 else "big"
        masks = (int(info.red_mask), int(info.green_mask), int(info.blue_mask))
        out = bytearray(width * height * 3)
        for y in range(height):
            row = y * info.bytes_per_line
            dest = y * width * 3
            for x in range(width):
                pixel = int.from_bytes(raw[row + x * nbytes : row + (x + 1) * nbytes], order)
                color = tuple(splash._unchannel(pixel, mask) for mask in masks)
                out[dest + x * 3 : dest + (x + 1) * 3] = bytes(color)
        return width, bytes(out)
    finally:
        lib.XCloseDisplay(connection)


def _find(rgb: bytes, width: int, color: tuple[int, int, int]) -> tuple[int, int]:
    needle = bytes(color)
    for i in range(0, len(rgb), 3):
        if rgb[i : i + 3] == needle:
            pixel = i // 3
            return pixel % width, pixel // width
    raise AssertionError(color)


@pytest.mark.skipif(
    shutil.which("Xvfb") is None or shutil.which("xwininfo") is None,
    reason="needs Xvfb and xwininfo (x11-utils)",
)
def test_paint_splash_covers_the_root_until_a_window_maps() -> None:
    display = ":96"
    proc = subprocess.Popen(
        ["Xvfb", display, "-screen", "0", "320x180x24", "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    connection = None
    try:
        deadline = time.time() + 5
        while splash.screen_size(display) is None:
            if time.time() > deadline or proc.poll() is not None:
                raise AssertionError("Xvfb did not open")
            time.sleep(0.05)
        assert splash.window_is_mapped(display) is False
        splash._REPORTED = False
        painted = splash.paint_splash(display)
        assert painted == (320, 180)
        rgb = splash.render_splash(320, 180)
        _width, grabbed = _grab(display)
        assert grabbed == rgb
        if shutil.which("xdpyinfo"):
            subprocess.run(
                ["xdpyinfo", "-display", display],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            assert splash.window_is_mapped(display) is False
            _width, grabbed = _grab(display)
            assert grabbed == rgb

        lib = splash._library()
        assert lib is not None
        lib.XCreateSimpleWindow.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_ulong,
            ctypes.c_ulong,
        ]
        lib.XCreateSimpleWindow.restype = ctypes.c_ulong
        lib.XMapWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        lib.XMapWindow.restype = ctypes.c_int
        connection = splash._open(lib, display)
        assert connection
        screen = lib.XDefaultScreen(connection)
        root = lib.XRootWindow(connection, screen)
        window = lib.XCreateSimpleWindow(connection, root, 0, 0, 40, 30, 0, 0, 0)
        lib.XMapWindow(connection, window)
        lib.XFlush(connection)
        assert splash.window_is_mapped(display) is True
    finally:
        if connection:
            splash._library().XCloseDisplay(connection)
        proc.kill()
        proc.wait(timeout=5)
