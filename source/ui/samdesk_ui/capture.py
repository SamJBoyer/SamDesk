"""Frame-buffer capture: one viewport frame to a cropped PNG.

Shared by the node preview stage (``tests/node_harness.py``,
``tools/scripts/node_preview.py``) and the MCP ``screenshot`` tool. Dear PyGui
hands the frame over as RGBA floats; this module copies it, crops it, and
encodes a PNG with ``zlib`` only, so the canvas image needs no Pillow.

``request_frame`` and the callback it registers must run on the frame thread.
``Frame.png`` is plain byte work and may run anywhere.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence

PNG_SIG = b"\x89PNG\r\n\x1a\n"

Box = tuple[int, int, int, int]  # left, top, right, bottom in pixels


def _chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def encode_png(width: int, height: int, rgb: bytes, *, level: int = 6) -> bytes:
    """An 8-bit RGB PNG from ``width * height * 3`` bytes."""
    expected = width * height * 3
    if len(rgb) != expected:
        raise ValueError(f"RGB buffer {len(rgb)} != {expected}")
    raw = bytearray()
    stride = width * 3
    for y in range(height):
        raw.append(0)
        raw.extend(rgb[y * stride : (y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        PNG_SIG
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), level))
        + _chunk(b"IEND", b"")
    )


def png_size(data: bytes) -> tuple[int, int]:
    """``(width, height)`` from a PNG's header."""
    if len(data) < 24 or data[:8] != PNG_SIG:
        raise ValueError("not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


class _ByteOfFloat(dict):
    """float32 bit pattern -> 0..255. The frame holds at most 256 patterns."""

    def __missing__(self, bits: int) -> int:
        value = struct.unpack("<f", struct.pack("<I", bits))[0]
        if value != value:  # NaN
            byte = 0
        else:
            byte = int(min(1.0, max(0.0, value)) * 255.0 + 0.5)
        self[bits] = byte
        return byte


@dataclass
class Frame:
    """One captured frame: RGBA float32 samples, row-major, copied out of Dear PyGui."""

    width: int
    height: int
    data: bytes

    def clamp(self, box: Optional[Sequence[float]]) -> Box:
        """``box`` rounded outward and cut to the frame. ``None`` is the whole frame."""
        if box is None:
            return 0, 0, self.width, self.height
        left = max(0, min(self.width, int(box[0])))
        top = max(0, min(self.height, int(box[1])))
        right = max(left, min(self.width, int(-(-box[2] // 1))))
        bottom = max(top, min(self.height, int(-(-box[3] // 1))))
        return left, top, right, bottom

    def rgb(self, box: Optional[Sequence[float]] = None) -> tuple[int, int, bytes]:
        """``(width, height, rgb bytes)`` for ``box`` (the whole frame by default)."""
        left, top, right, bottom = self.clamp(box)
        width, height = right - left, bottom - top
        if width <= 0 or height <= 0:
            raise ValueError("the crop box is empty or outside the frame")
        table = _ByteOfFloat()
        lookup = table.__getitem__
        samples = memoryview(self.data).cast("I")
        out = bytearray()
        for y in range(top, bottom):
            start = (y * self.width + left) * 4
            row = bytearray(map(lookup, samples[start : start + width * 4]))
            del row[3::4]
            out += row
        return width, height, bytes(out)

    def png(self, box: Optional[Sequence[float]] = None) -> bytes:
        """PNG bytes of ``box`` (the whole frame by default)."""
        width, height, rgb = self.rgb(box)
        return encode_png(width, height, rgb)


def request_frame(on_frame: Callable[[Frame], None]) -> None:
    """Ask Dear PyGui for the next rendered frame. Frame thread only.

    ``on_frame`` is called with the copied :class:`Frame` from the Dear PyGui
    callback queue, one or two frames later. The viewport must be shown: a
    minimized viewport renders nothing and the callback never arrives.
    """
    import dearpygui.dearpygui as dpg

    def arrived(_sender: Any, buffer: Any) -> None:
        width, height = int(buffer.get_width()), int(buffer.get_height())
        on_frame(Frame(width, height, bytes(memoryview(buffer))))

    dpg.output_frame_buffer(callback=arrived)
