"""Aesthetic scorer for Selkies captures (`scripts/preview.py`)."""

from __future__ import annotations

import json
import struct
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS = str(ROOT / "tools" / "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import preview  # noqa: E402


INK = (10, 12, 18)


def solid(width: int, height: int, color) -> bytes:
    r, g, b = color
    return bytes([r, g, b] * (width * height))


def letterboxed(width: int, height: int, left: int, right: int, top: int, bottom: int, color=INK) -> bytes:
    rgb = bytearray(width * height * 3)
    for y in range(top, height - bottom):
        for x in range(left, width - right):
            i = (y * width + x) * 3
            rgb[i : i + 3] = bytes(color)
    return bytes(rgb)


def xwd_truecolor(width: int, height: int, rgb: bytes, name: bytes = b"root\0") -> bytes:
    bits_per_pixel = 32
    bytes_per_line = width * 4
    pixels = bytearray(bytes_per_line * height)
    for y in range(height):
        for x in range(width):
            i = (y * width + x) * 3
            r, g, b = rgb[i], rgb[i + 1], rgb[i + 2]
            value = (r << 16) | (g << 8) | b
            off = y * bytes_per_line + x * 4
            pixels[off : off + 4] = value.to_bytes(4, "little")
    header_size = 100 + len(name)
    fields = [0] * 25
    fields[0] = header_size
    fields[1] = 7
    fields[2] = 2
    fields[3] = 24
    fields[4] = width
    fields[5] = height
    fields[7] = 0
    fields[11] = bits_per_pixel
    fields[12] = bytes_per_line
    fields[14] = 0xFF0000
    fields[15] = 0x00FF00
    fields[16] = 0x0000FF
    fields[19] = 0
    header = struct.pack(">25I", *fields) + name
    return header + bytes(pixels)


def test_rgb_survives_encode_decode() -> None:
    rgb = bytes([10, 12, 18, 64, 220, 255, 232, 92, 196, 255, 186, 72])
    png = preview.encode_png(2, 2, rgb)
    width, height, out = preview.decode_png(png)
    assert (width, height, out) == (2, 2, rgb)


def test_truecolor_pixels() -> None:
    rgb = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 255])
    dump = xwd_truecolor(2, 2, rgb)
    width, height, out = preview.parse_xwd(dump)
    assert (width, height, out) == (2, 2, rgb)


def test_full_bleed_ink_is_aligned() -> None:
    rgb = solid(40, 20, INK)
    report = preview.score_rgb(40, 20, rgb)
    assert report.aligned
    assert not report.blank
    assert report.fill == 1.0
    assert report.issues == []


def test_black_frame_is_blank() -> None:
    report = preview.score_rgb(40, 20, solid(40, 20, (0, 0, 0)))
    assert report.blank
    assert not report.aligned
    assert any("blank" in issue for issue in report.issues)


def test_letterbox_is_flagged() -> None:
    rgb = letterboxed(40, 20, left=8, right=8, top=4, bottom=4)
    report = preview.score_rgb(40, 20, rgb)
    assert not report.aligned
    assert not report.blank
    assert (report.left, report.right, report.top, report.bottom) == (8, 8, 4, 4)
    assert report.fill == 0.36
    assert any("left" in issue for issue in report.issues)
    assert any("top" in issue for issue in report.issues)


def test_png_path_roundtrip() -> None:
    rgb = letterboxed(32, 16, 4, 4, 2, 2)
    png = preview.encode_png(32, 16, rgb)
    report = preview.score_png(png, source="png")
    assert report.source == "png"
    assert not report.aligned


def test_jpeg_without_pillow_explains_how_to_read_it() -> None:
    jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF"
    with mock.patch("preview._pillow_rgb", side_effect=ImportError("no pillow")):
        with pytest.raises(ValueError) as ctx:
            preview.load_rgb(jpeg)
    assert "pillow" in str(ctx.value).lower()


def test_compressed_letterbox_is_still_flagged() -> None:
    import io

    PILImage = pytest.importorskip("PIL.Image")

    rgb = letterboxed(80, 40, 12, 12, 6, 6)
    image = PILImage.frombytes("RGB", (80, 40), rgb)
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=70)
    report = preview.score_png(buf.getvalue(), source="jpeg")
    assert not report.aligned
    assert report.left > 0
    assert report.top > 0


def test_from_png_writes_json_and_fails_when_misaligned(tmp_path: Path) -> None:
    rgb = letterboxed(32, 16, 6, 6, 3, 3)
    src = tmp_path / "in.png"
    out = tmp_path / "preview.png"
    src.write_bytes(preview.encode_png(32, 16, rgb))
    code = preview.main(["--from-png", str(src), "--out", str(out)])
    assert code == 1
    assert out.is_file()
    data = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    assert data["aligned"] is False
    assert data["left"] > 0


def test_auto_falls_back_to_x11_when_browser_fails() -> None:
    rgb = solid(8, 4, INK)
    png = preview.encode_png(8, 4, rgb)
    with mock.patch("preview.capture_browser", side_effect=RuntimeError("no chromium")):
        with mock.patch("preview.capture_x11", return_value=(png, "x11-docker")):
            data, source = preview.capture("auto")
    assert source == "x11-docker"
    assert data == png
