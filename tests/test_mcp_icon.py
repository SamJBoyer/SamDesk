"""The MCP handshake icon is the desktop mark, as a PNG data URI."""

from __future__ import annotations

import base64
import struct
import zlib
from pathlib import Path

from samdesk_engine.mcp.icon import desktop_rgba, icon_fields, mark_path

ROOT = Path(__file__).resolve().parents[1]


def _decode_png(data: bytes) -> tuple[int, int, bytes]:
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    pos = 8
    width = height = 0
    idat = b""
    while pos + 8 <= len(data):
        size = struct.unpack_from(">I", data, pos)[0]
        tag = data[pos + 4 : pos + 8]
        chunk = data[pos + 8 : pos + 8 + size]
        pos += 12 + size
        if tag == b"IHDR":
            width, height, bit, color = struct.unpack_from(">IIBB", chunk)
            assert bit == 8 and color == 6
        elif tag == b"IDAT":
            idat += chunk
        elif tag == b"IEND":
            break
    raw = zlib.decompress(idat)
    rows = bytearray()
    stride = width * 4
    index = 0
    for _ in range(height):
        assert raw[index] == 0
        index += 1
        rows.extend(raw[index : index + stride])
        index += stride
    return width, height, bytes(rows)


def test_handshake_icon_is_the_desktop_mark() -> None:
    # The committed mark. test_brand_tab checks it matches install_desktop_icon's
    # output; tools/scripts/samdesk.ico is git-ignored and absent on CI.
    assert mark_path() == ROOT / "source" / "docker" / "samdesk.ico"
    parsed = desktop_rgba()
    assert parsed is not None
    width, height, rgba = parsed
    assert (width, height) == (32, 32)
    # The rounded tile leaves the corner clear and paints the frame cyan.
    assert rgba[:4] == b"\x00\x00\x00\x00"
    assert rgba[(2 * width + 16) * 4 : (2 * width + 16) * 4 + 3] == bytes((64, 220, 255))

    fields = icon_fields()
    assert fields is not None
    src = str(fields["src"])
    assert src.startswith("data:image/png;base64,")
    assert fields["mime_type"] == "image/png"
    assert fields["sizes"] == ["32x32"]
    png = base64.b64decode(src.removeprefix("data:image/png;base64,"))
    assert _decode_png(png) == (width, height, rgba)
