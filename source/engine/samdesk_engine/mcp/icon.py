"""The desktop mark as an MCP server icon.

Cursor (and any other client that follows the 2025-11-25 icon fields) reads
``serverInfo.icons`` from the handshake. The bytes are ``source/docker/samdesk.ico``,
the same file the desktop shortcut uses. The wire form is a PNG data URI,
which clients have to accept; ICO is not a handshake MIME type.
"""

from __future__ import annotations

import base64
import logging
import struct
import zlib
from pathlib import Path

from samdesk_contracts.paths import resolve_source_root

log = logging.getLogger("samdesk.engine")

_PNG_SIG = b"\x89PNG\r\n\x1a\n"


def mark_path() -> Path:
    """The committed desktop mark, inside the source tree the Engine always has."""
    return resolve_source_root() / "docker" / "samdesk.ico"


def desktop_rgba() -> tuple[int, int, bytes] | None:
    """Top-down RGBA of the desktop mark, or None when the file is not that ICO."""
    path = mark_path()
    try:
        data = path.read_bytes()
    except OSError as exc:
        log.warning("MCP server icon not read (%s): %s", path, exc)
        return None
    parsed = _ico_rgba(data)
    if parsed is None:
        log.warning("MCP server icon %s is not a 32-bit ICO", path)
        return None
    return parsed


def icon_fields() -> dict[str, object] | None:
    """Arguments for ``mcp`` ``Icon``: a PNG data URI of the desktop mark."""
    parsed = desktop_rgba()
    if parsed is None:
        return None
    width, height, rgba = parsed
    png = _png(width, height, rgba)
    encoded = base64.b64encode(png).decode("ascii")
    return {
        "src": f"data:image/png;base64,{encoded}",
        "mime_type": "image/png",
        "sizes": [f"{width}x{height}"],
    }


def _ico_rgba(data: bytes) -> tuple[int, int, bytes] | None:
    """One 32-bit uncompressed image from an ICO, as top-down RGBA."""
    if len(data) < 22 or data[:4] != b"\x00\x00\x01\x00":
        return None
    count = struct.unpack_from("<H", data, 4)[0]
    if count != 1:
        return None
    width_b, height_b, _colors, _reserved, _planes, bitcount, nbytes, offset = struct.unpack_from(
        "<BBBBHHII", data, 6
    )
    if bitcount != 32 or offset + 40 > len(data):
        return None
    header = struct.unpack_from("<IIIHHIIIIII", data, offset)
    dib_size, dib_w, dib_h, planes, dib_bits, compression = header[:6]
    if dib_size < 40 or planes != 1 or dib_bits != 32 or compression != 0:
        return None
    width = dib_w or width_b
    # The DIB height counts the XOR bitmap and the AND mask.
    height = (dib_h // 2) or height_b
    if width <= 0 or height <= 0 or width > 256 or height > 256:
        return None
    row = width * 4
    xor_size = row * height
    xor_at = offset + dib_size
    if xor_at + xor_size > len(data):
        return None
    if nbytes and offset + nbytes > len(data):
        return None
    out = bytearray(xor_size)
    xor = data[xor_at : xor_at + xor_size]
    for y in range(height):
        src = xor[(height - 1 - y) * row : (height - y) * row]
        dst = y * row
        for x in range(width):
            b, g, r, a = src[x * 4 : x * 4 + 4]
            out[dst + x * 4 : dst + x * 4 + 4] = bytes((r, g, b, a))
    return width, height, bytes(out)


def _png(width: int, height: int, rgba: bytes) -> bytes:
    raw = bytearray()
    row = width * 4
    for y in range(height):
        raw.append(0)
        raw.extend(rgba[y * row : (y + 1) * row])

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return _PNG_SIG + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b"")
