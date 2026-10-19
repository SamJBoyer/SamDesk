#!/usr/bin/env python3
"""Create a Windows desktop shortcut that launches SamDesk in the browser.

    python scripts/install_desktop_icon.py

The shortcut runs ``scripts/launch.py``: start Docker / the compose stack if
needed, then open http://127.0.0.1:8082.
"""

from __future__ import annotations

import os
import struct
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOT = REPO_ROOT / "source"
LAUNCH_PY = Path(__file__).resolve().parent / "launch.py"
ICON_PATH = Path(__file__).resolve().parent / "samdesk.ico"
SHORTCUT_NAME = "SamDesk.lnk"

INK = (10, 12, 18, 255)
SIGNAL = (64, 220, 255, 255)
PAPER = (228, 232, 240, 255)
NODE = (16, 18, 26, 255)


def _desktop_dir() -> Path:
    if sys.platform == "win32":
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "[Environment]::GetFolderPath('Desktop')",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        text = (result.stdout or "").strip()
        if result.returncode == 0 and text:
            path = Path(text)
            if path.is_dir():
                return path
    for candidate in (
        Path.home() / "Desktop",
        Path(os.environ.get("USERPROFILE", "")) / "Desktop",
        Path(os.environ.get("USERPROFILE", "")) / "OneDrive" / "Desktop",
    ):
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError("Desktop folder not found")


def _set_px(
    pixels: list[tuple[int, int, int, int]], size: int, x: int, y: int, color
) -> None:
    if 0 <= x < size and 0 <= y < size:
        pixels[y * size + x] = color


def _fill_rect(
    pixels: list[tuple[int, int, int, int]],
    size: int,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    color,
) -> None:
    for y in range(y0, y1):
        for x in range(x0, x1):
            _set_px(pixels, size, x, y, color)


def _inside_rounded(x: int, y: int, size: int, inset: int, radius: int) -> bool:
    left = inset
    top = inset
    right = size - 1 - inset
    bottom = size - 1 - inset
    if x < left or x > right or y < top or y > bottom:
        return False
    cx = x
    cy = y
    if left + radius <= cx <= right - radius or top + radius <= cy <= bottom - radius:
        return True
    corners = (
        (left + radius, top + radius),
        (right - radius, top + radius),
        (left + radius, bottom - radius),
        (right - radius, bottom - radius),
    )
    for ox, oy in corners:
        if (cx - ox) ** 2 + (cy - oy) ** 2 <= radius**2:
            return True
    return False


def render_icon_rgba(size: int = 32) -> list[tuple[int, int, int, int]]:
    """Ink tile, cyan rounded frame, one node block — AETHER palette."""
    pixels = [(0, 0, 0, 0)] * (size * size)
    radius = max(4, size // 6)
    for y in range(size):
        for x in range(size):
            if _inside_rounded(x, y, size, 1, radius):
                _set_px(pixels, size, x, y, INK)
            if _inside_rounded(x, y, size, 1, radius) and not _inside_rounded(
                x, y, size, 3, max(2, radius - 2)
            ):
                _set_px(pixels, size, x, y, SIGNAL)

    # Graph "desk": one node and a signal pin.
    scale = size / 32
    nx0, ny0 = int(8 * scale), int(10 * scale)
    nx1, ny1 = int(24 * scale), int(22 * scale)
    _fill_rect(pixels, size, nx0, ny0, nx1, ny1, NODE)
    _fill_rect(pixels, size, nx0, ny0, nx1, ny0 + max(2, int(3 * scale)), SIGNAL)
    pin = int(16 * scale)
    _fill_rect(
        pixels,
        size,
        pin - 1,
        ny1,
        pin + 2,
        min(size - 4, ny1 + max(3, int(5 * scale))),
        SIGNAL,
    )
    _set_px(pixels, size, pin, min(size - 3, ny1 + max(3, int(5 * scale))), PAPER)
    return pixels


def write_ico(path: Path, size: int = 32) -> None:
    """Write a 32-bit ICO (DIB + AND mask) from ``render_icon_rgba``."""
    pixels = render_icon_rgba(size)
    xor = bytearray()
    for y in range(size - 1, -1, -1):
        for x in range(size):
            r, g, b, a = pixels[y * size + x]
            xor.extend((b, g, r, a))
    row_and = ((size + 31) // 32) * 4
    and_mask = bytes(row_and * size)

    header_size = 40
    dib = struct.pack(
        "<IIIHHIIIIII",
        header_size,
        size,
        size * 2,
        1,
        32,
        0,
        len(xor),
        0,
        0,
        0,
        0,
    )
    image = dib + xor + and_mask
    offset = 6 + 16
    icondir = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack(
        "<BBBBHHII",
        size if size < 256 else 0,
        size if size < 256 else 0,
        0,
        0,
        1,
        32,
        len(image),
        offset,
    )
    path.write_bytes(icondir + entry + image)


def _create_windows_shortcut(desktop: Path, python_exe: Path) -> Path:
    lnk = desktop / SHORTCUT_NAME
    write_ico(ICON_PATH)
    env = os.environ.copy()
    env["SAMDESK_LNK"] = str(lnk)
    env["SAMDESK_PY"] = str(python_exe)
    env["SAMDESK_LAUNCH"] = str(LAUNCH_PY)
    env["SAMDESK_ROOT"] = str(SOURCE_ROOT)
    env["SAMDESK_ICO"] = str(ICON_PATH)
    script = r"""
$ws = New-Object -ComObject WScript.Shell
$sc = $ws.CreateShortcut($env:SAMDESK_LNK)
$sc.TargetPath = $env:SAMDESK_PY
$sc.Arguments = '"' + $env:SAMDESK_LAUNCH + '"'
$sc.WorkingDirectory = $env:SAMDESK_ROOT
$sc.WindowStyle = 1
$sc.Description = "Start SamDesk and open the Selkies canvas"
$sc.IconLocation = $env:SAMDESK_ICO
$sc.Save()
"""
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0 or not lnk.is_file():
        err = (result.stderr or result.stdout or "shortcut create failed").strip()
        raise RuntimeError(err)
    return lnk


def main() -> int:
    if not LAUNCH_PY.is_file():
        print(f"error: missing {LAUNCH_PY}", file=sys.stderr)
        return 1
    python_exe = Path(sys.executable)
    if not python_exe.is_file():
        print(f"error: python not found at {python_exe}", file=sys.stderr)
        return 1
    try:
        desktop = _desktop_dir()
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if sys.platform != "win32":
        print(
            "This installer writes a Windows .lnk. On this OS, run:\n"
            f"  {python_exe} {LAUNCH_PY}",
            file=sys.stderr,
        )
        return 1

    try:
        lnk = _create_windows_shortcut(desktop, python_exe)
    except Exception as exc:
        print(f"error: could not create desktop shortcut: {exc}", file=sys.stderr)
        return 1

    print(f"Desktop icon: {lnk}")
    print(f"Double-click it to start the container and open {LAUNCH_PY.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
