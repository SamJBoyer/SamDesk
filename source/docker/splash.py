"""Boot splash on the Xvfb root while the canvas is still starting.

Selkies starts streaming before Dear PyGui maps a window. Until then the
root is true black and a browser that connects sees the same picture as a
dropped stream, with the status line hidden once the peer is up. This
module paints a samdesk plate on that root first. The canvas window covers
it. The display connection stays open until this process exits: on this
Xvfb a later client such as ``xdpyinfo`` clears the root when it
disconnects if nobody is still connected. A failure here must not stop
the container.

Colors are the ink, paper, signal, and muted tokens from
``samdesk_contracts.chrome``. They are restated because this runs before
those packages are imported.
"""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator

# samdesk_contracts.chrome
INK = (10, 12, 18)
PAPER = (228, 232, 240)
SIGNAL = (64, 220, 255)
MUTED = (140, 150, 168)
NODE = (16, 18, 26)

NAME = "samdesk"
STATE = "starting"

_TRUE_COLOR = 4
_RETAIN_PERMANENT = 1
_CHILD_LINE = re.compile(r"^\s+(\d+) child", re.MULTILINE)

# 5x7 glyphs, leftmost column first. The plate only needs these letters.
_FONT = {
    "a": (
        ".....",
        ".###.",
        "....#",
        ".####",
        "#...#",
        ".####",
        ".....",
    ),
    "d": (
        "....#",
        "....#",
        ".###.",
        "#...#",
        "#...#",
        ".###.",
        ".....",
    ),
    "e": (
        ".....",
        ".###.",
        "#...#",
        "#####",
        "#....",
        ".###.",
        ".....",
    ),
    "g": (
        ".....",
        ".###.",
        "#...#",
        "#...#",
        ".####",
        "....#",
        ".###.",
    ),
    "i": (
        "..#..",
        ".....",
        "..#..",
        "..#..",
        "..#..",
        "..#..",
        ".....",
    ),
    "k": (
        ".....",
        "#...#",
        "#..#.",
        "###..",
        "#..#.",
        "#...#",
        ".....",
    ),
    "m": (
        ".....",
        "##.##",
        "#.#.#",
        "#.#.#",
        "#.#.#",
        "#.#.#",
        ".....",
    ),
    "n": (
        ".....",
        "#.##.",
        "##..#",
        "#...#",
        "#...#",
        "#...#",
        ".....",
    ),
    "r": (
        ".....",
        "#.##.",
        "##..#",
        "#....",
        "#....",
        "#....",
        ".....",
    ),
    "s": (
        ".###.",
        "#....",
        "#....",
        ".###.",
        "....#",
        "....#",
        ".###.",
    ),
    "t": (
        "..#..",
        "#####",
        "..#..",
        "..#..",
        "..#..",
        "..##.",
        ".....",
    ),
    " ": (
        ".....",
        ".....",
        ".....",
        ".....",
        ".....",
        ".....",
        ".....",
    ),
}

_LIB = None
_PIXMAP = 0
_CONNECTION = None
_CONNECTION_NAME = None
_REPORTED = False
_ERROR_HANDLER = None


def render_splash(width: int, height: int) -> bytes:
    """RGB bytes of the boot plate for a screen of this size."""
    rgb, _bounds = _render(width, height)
    return rgb


def paint_splash(display: str | None = None) -> tuple[int, int] | None:
    """Paint the plate onto the root. The size painted, or None.

    The display connection is kept. Closing it lets the next client that
    exits (``xdpyinfo`` during canvas boot, ``xwininfo`` in the watcher)
    clear the root back to black.
    """
    try:
        return _paint(display)
    except Exception as exc:
        _report(f"{exc.__class__.__name__}: {exc}")
        return None


def screen_size(display: str | None = None) -> tuple[int, int] | None:
    """Pixel size of the X screen, or None when the display cannot be read."""
    try:
        lib = _library()
    except OSError:
        return None
    if lib is None:
        return None
    connection = _open(lib, display)
    if connection is None:
        return None
    try:
        screen = lib.XDefaultScreen(connection)
        return lib.XDisplayWidth(connection, screen), lib.XDisplayHeight(connection, screen)
    finally:
        # DestroyAll on a client that is about to exit clears the root plate.
        lib.XSetCloseDownMode(connection, _RETAIN_PERMANENT)
        lib.XCloseDisplay(connection)


def window_is_mapped(display: str | None = None) -> bool | None:
    """Whether the root has a child window.

    False means the canvas has not mapped yet. True means it has. None means
    the check could not be made; the caller should stop rather than paint
    over a window it failed to see.
    """
    env = os.environ.copy()
    if display:
        env["DISPLAY"] = display
    try:
        result = subprocess.run(
            ["xwininfo", "-root", "-children"],
            env=env,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode != 0:
        return None
    text = result.stdout or ""
    if re.search(r"\b0 children\b", text):
        return False
    if _CHILD_LINE.search(text):
        return True
    return None


def watch_splash(display: str | None = None, shown: tuple[int, int] | None = None) -> None:
    """Keep the plate fitted to the screen until a window is mapped.

    Selkies can resize Xvfb when the browser connects, which would otherwise
    leave the plate at the old size and black bars around it. The first paint
    belongs to the caller so it is on screen before the canvas process starts.
    """
    try:
        _watch(display, shown)
    except Exception as exc:
        _report(f"{exc.__class__.__name__}: {exc}")


def _watch(display: str | None, shown: tuple[int, int] | None) -> None:
    while True:
        time.sleep(0.4)
        mapped = window_is_mapped(display)
        if mapped is not False:
            return
        size = screen_size(display)
        if size and size != shown:
            painted = paint_splash(display)
            if painted:
                shown = painted


def _render(width: int, height: int) -> tuple[bytes, tuple[int, int, int, int]]:
    width = max(1, int(width))
    height = max(1, int(height))
    buf = bytearray(bytes(INK) * (width * height))
    bounds = [width, height, 0, 0]
    scale, state_scale, mark = _fit(width, height)
    word_w, word_h = _text_size(NAME, scale)
    _state_w, state_h = _text_size(STATE, state_scale)
    gap = max(8, scale * 2)
    rule_h = max(2, scale // 6)
    rule_w = max(scale * 4, word_w // 3)
    block_h = mark + gap + word_h + (gap // 2) + rule_h + (gap // 2) + state_h
    y = max(0, (height - block_h) // 2)
    _draw_mark(buf, width, height, (width - mark) // 2, y, mark, bounds)
    y += mark + gap
    _draw_text(buf, width, height, NAME, (width - word_w) // 2, y, scale, PAPER, bounds)
    y += word_h + (gap // 2)
    _fill_rect(
        buf,
        width,
        height,
        (width - rule_w) // 2,
        y,
        (width + rule_w) // 2,
        y + rule_h,
        SIGNAL,
        bounds,
    )
    y += rule_h + (gap // 2)
    _draw_text(
        buf,
        width,
        height,
        STATE,
        (width - _state_w) // 2,
        y,
        state_scale,
        MUTED,
        bounds,
    )
    if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
        box = (0, 0, 0, 0)
    else:
        box = (bounds[0], bounds[1], bounds[2], bounds[3])
    return bytes(buf), box


def _fit(width: int, height: int) -> tuple[int, int, int]:
    """Largest scale whose plate fits, and the mark size at that scale."""
    chosen = 2
    for candidate in range(14, 1, -1):
        mark = candidate * 8
        state_scale = max(2, (candidate * 2) // 3)
        word_w, word_h = _text_size(NAME, candidate)
        state_w, state_h = _text_size(STATE, state_scale)
        gap = max(8, candidate * 2)
        rule_h = max(2, candidate // 6)
        block_w = max(mark, word_w, state_w)
        block_h = mark + gap + word_h + (gap // 2) + rule_h + (gap // 2) + state_h
        if block_w <= width - 8 and block_h <= height - 8:
            chosen = candidate
            break
    state_scale = max(2, (chosen * 2) // 3)
    return chosen, state_scale, chosen * 8


def _text_size(text: str, scale: int) -> tuple[int, int]:
    if not text:
        return 0, 7 * scale
    return ((len(text) * 6 - 1) * scale, 7 * scale)


def _draw_text(buf, width, height, text, x, y, scale, color, bounds) -> None:
    cursor = x
    for char in text:
        glyph = _FONT.get(char, _FONT[" "])
        for row, bits in enumerate(glyph):
            for col, pixel in enumerate(bits):
                if pixel != "#":
                    continue
                _fill_rect(
                    buf,
                    width,
                    height,
                    cursor + col * scale,
                    y + row * scale,
                    cursor + (col + 1) * scale,
                    y + (row + 1) * scale,
                    color,
                    bounds,
                )
        cursor += 6 * scale


def _draw_mark(buf, width, height, origin_x, origin_y, size, bounds) -> None:
    """The desktop mark: ink tile, signal frame, one node and its pin."""
    if size < 8:
        return
    radius = max(4, size // 6)
    inner = max(2, radius - 2)
    for y in range(size):
        for x in range(size):
            if not _inside_rounded(x, y, size, 1, radius):
                continue
            color = INK
            if not _inside_rounded(x, y, size, 3, inner):
                color = SIGNAL
            _put(buf, width, height, origin_x + x, origin_y + y, color, bounds)
    scale = size / 32
    nx0, ny0 = int(8 * scale), int(10 * scale)
    nx1, ny1 = int(24 * scale), int(22 * scale)
    _fill_rect(
        buf, width, height,
        origin_x + nx0, origin_y + ny0,
        origin_x + nx1, origin_y + ny1,
        NODE, bounds,
    )
    _fill_rect(
        buf, width, height,
        origin_x + nx0, origin_y + ny0,
        origin_x + nx1, origin_y + ny0 + max(2, int(3 * scale)),
        SIGNAL, bounds,
    )
    pin = int(16 * scale)
    pin_end = min(size - 4, ny1 + max(3, int(5 * scale)))
    _fill_rect(
        buf, width, height,
        origin_x + pin - 1, origin_y + ny1,
        origin_x + pin + 2, origin_y + pin_end,
        SIGNAL, bounds,
    )
    _put(
        buf, width, height,
        origin_x + pin, origin_y + min(size - 3, pin_end),
        PAPER, bounds,
    )


def _inside_rounded(x: int, y: int, size: int, inset: int, radius: int) -> bool:
    left = inset
    top = inset
    right = size - 1 - inset
    bottom = size - 1 - inset
    if x < left or x > right or y < top or y > bottom:
        return False
    if left + radius <= x <= right - radius or top + radius <= y <= bottom - radius:
        return True
    radius_sq = radius * radius
    for ox, oy in (
        (left + radius, top + radius),
        (right - radius, top + radius),
        (left + radius, bottom - radius),
        (right - radius, bottom - radius),
    ):
        if (x - ox) ** 2 + (y - oy) ** 2 <= radius_sq:
            return True
    return False


def _fill_rect(buf, width, height, x0, y0, x1, y1, color, bounds) -> None:
    x0 = max(0, x0)
    y0 = max(0, y0)
    x1 = min(width, x1)
    y1 = min(height, y1)
    if x1 <= x0 or y1 <= y0:
        return
    for y in range(y0, y1):
        row = (y * width + x0) * 3
        span = (x1 - x0) * 3
        buf[row : row + span] = bytes(color) * (x1 - x0)
    if color != INK:
        bounds[0] = min(bounds[0], x0)
        bounds[1] = min(bounds[1], y0)
        bounds[2] = max(bounds[2], x1)
        bounds[3] = max(bounds[3], y1)


def _put(buf, width, height, x, y, color, bounds) -> None:
    if not 0 <= x < width or not 0 <= y < height:
        return
    i = (y * width + x) * 3
    buf[i : i + 3] = bytes(color)
    if color != INK:
        bounds[0] = min(bounds[0], x)
        bounds[1] = min(bounds[1], y)
        bounds[2] = max(bounds[2], x + 1)
        bounds[3] = max(bounds[3], y + 1)


def _runs(
    rgb: bytes, width: int, box: tuple[int, int, int, int]
) -> Iterator[tuple[int, int, int, tuple[int, int, int]]]:
    x0, y0, x1, y1 = box
    for y in range(y0, y1):
        row = y * width * 3
        x = x0
        while x < x1:
            i = row + x * 3
            color = (rgb[i], rgb[i + 1], rgb[i + 2])
            end = x + 1
            while end < x1:
                j = row + end * 3
                if (rgb[j], rgb[j + 1], rgb[j + 2]) != color:
                    break
                end += 1
            if color != INK:
                yield x, y, end - x, color
            x = end


def _hold(lib, display: str | None):
    """The splash display connection. Reused so a later client cannot clear it."""
    global _CONNECTION, _CONNECTION_NAME
    name = display or ""
    if _CONNECTION is not None and _CONNECTION_NAME == name:
        return _CONNECTION
    if _CONNECTION is not None:
        lib.XSetCloseDownMode(_CONNECTION, _RETAIN_PERMANENT)
        lib.XCloseDisplay(_CONNECTION)
        _CONNECTION = None
    connection = _open(lib, display)
    if connection is None:
        return None
    _CONNECTION = connection
    _CONNECTION_NAME = name
    return connection


def _paint(display: str | None) -> tuple[int, int] | None:
    global _PIXMAP
    lib = _library()
    if lib is None:
        _report("libX11 is not available")
        return None
    connection = _hold(lib, display)
    if connection is None:
        _report("display did not open")
        return None
    gc = None
    pixmap = 0
    try:
        screen = lib.XDefaultScreen(connection)
        root = lib.XRootWindow(connection, screen)
        width = lib.XDisplayWidth(connection, screen)
        height = lib.XDisplayHeight(connection, screen)
        depth = lib.XDefaultDepth(connection, screen)
        if width < 1 or height < 1:
            _report("display has no size")
            return None
        visual = lib.XDefaultVisual(connection, screen)
        masks = _visual_masks(visual)
        if masks is None:
            _report("display is not true color")
            return None
        rgb, box = _render(width, height)
        gc = lib.XCreateGC(connection, root, 0, None)
        if not gc:
            _report("could not create a graphics context")
            return None
        pixmap = lib.XCreatePixmap(connection, root, width, height, depth)
        if not pixmap:
            _report("could not create the background pixmap")
            return None
        _fill(lib, connection, pixmap, gc, masks, 0, 0, width, height, INK)
        for x, y, span, color in _runs(rgb, width, box):
            _fill(lib, connection, pixmap, gc, masks, x, y, span, 1, color)
        lib.XCopyArea(connection, pixmap, root, gc, 0, 0, width, height, 0, 0)
        lib.XSetWindowBackgroundPixmap(connection, root, pixmap)
        lib.XClearWindow(connection, root)
        lib.XSync(connection, False)
        previous = _PIXMAP
        _PIXMAP = pixmap
        pixmap = 0
        if previous:
            lib.XFreePixmap(connection, previous)
        lib.XSetCloseDownMode(connection, _RETAIN_PERMANENT)
        return width, height
    finally:
        if pixmap:
            lib.XFreePixmap(connection, pixmap)
        if gc:
            lib.XFreeGC(connection, gc)


def _fill(lib, connection, drawable, gc, masks, x, y, width, height, color) -> None:
    lib.XSetForeground(connection, gc, _pixel(masks, color))
    lib.XFillRectangle(connection, drawable, gc, x, y, width, height)


def _pixel(masks: tuple[int, int, int], color: tuple[int, int, int]) -> int:
    red, green, blue = masks
    return _channel(color[0], red) | _channel(color[1], green) | _channel(color[2], blue)


def _channel(value: int, mask: int) -> int:
    if not mask:
        return 0
    shift = (mask & -mask).bit_length() - 1
    width = mask.bit_count()
    if width >= 8:
        field = value << (width - 8)
    else:
        field = value >> (8 - width)
    return (field << shift) & mask


def _unchannel(pixel: int, mask: int) -> int:
    if not mask:
        return 0
    shift = (mask & -mask).bit_length() - 1
    width = mask.bit_count()
    field = (pixel & mask) >> shift
    if width >= 8:
        return (field >> (width - 8)) & 0xFF
    return (field << (8 - width)) & 0xFF


class _Visual(ctypes.Structure):
    _fields_ = [
        ("ext_data", ctypes.c_void_p),
        ("visualid", ctypes.c_ulong),
        ("c_class", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
        ("bits_per_rgb", ctypes.c_int),
        ("map_entries", ctypes.c_int),
    ]


def _visual_masks(visual) -> tuple[int, int, int] | None:
    if not visual:
        return None
    info = ctypes.cast(visual, ctypes.POINTER(_Visual)).contents
    if info.c_class != _TRUE_COLOR or not info.red_mask:
        return None
    return int(info.red_mask), int(info.green_mask), int(info.blue_mask)


def _library():
    global _LIB, _ERROR_HANDLER
    if _LIB is not None:
        return _LIB
    try:
        lib = ctypes.CDLL("libX11.so.6")
    except OSError:
        return None
    # Before any other X call, so the splash thread can use the connection
    # the entrypoint opened.
    lib.XInitThreads.argtypes = []
    lib.XInitThreads.restype = ctypes.c_int
    lib.XInitThreads()
    lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    lib.XOpenDisplay.restype = ctypes.c_void_p
    lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
    lib.XCloseDisplay.restype = ctypes.c_int
    lib.XDefaultScreen.argtypes = [ctypes.c_void_p]
    lib.XDefaultScreen.restype = ctypes.c_int
    lib.XRootWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.XRootWindow.restype = ctypes.c_ulong
    lib.XDisplayWidth.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.XDisplayWidth.restype = ctypes.c_int
    lib.XDisplayHeight.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.XDisplayHeight.restype = ctypes.c_int
    lib.XDefaultDepth.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.XDefaultDepth.restype = ctypes.c_int
    lib.XDefaultVisual.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.XDefaultVisual.restype = ctypes.c_void_p
    lib.XCreateGC.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
    lib.XCreateGC.restype = ctypes.c_void_p
    lib.XFreeGC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.XFreeGC.restype = ctypes.c_int
    lib.XCreatePixmap.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
    ]
    lib.XCreatePixmap.restype = ctypes.c_ulong
    lib.XFreePixmap.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    lib.XFreePixmap.restype = ctypes.c_int
    lib.XSetForeground.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
    lib.XSetForeground.restype = ctypes.c_int
    lib.XFillRectangle.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
        ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint,
    ]
    lib.XFillRectangle.restype = ctypes.c_int
    lib.XCopyArea.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p,
        ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint,
        ctypes.c_int, ctypes.c_int,
    ]
    lib.XCopyArea.restype = ctypes.c_int
    lib.XSetWindowBackgroundPixmap.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
    lib.XSetWindowBackgroundPixmap.restype = ctypes.c_int
    lib.XClearWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    lib.XClearWindow.restype = ctypes.c_int
    lib.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.XSync.restype = ctypes.c_int
    lib.XFlush.argtypes = [ctypes.c_void_p]
    lib.XFlush.restype = ctypes.c_int
    lib.XSetCloseDownMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.XSetCloseDownMode.restype = ctypes.c_int
    lib.XSetErrorHandler.argtypes = [ctypes.c_void_p]
    lib.XSetErrorHandler.restype = ctypes.c_void_p
    # A protocol error must not abort the entrypoint. The default handler exits.
    _ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(
        lambda _display, _event: 0
    )
    lib.XSetErrorHandler(ctypes.cast(_ERROR_HANDLER, ctypes.c_void_p))
    _LIB = lib
    return lib


def _open(lib, display: str | None):
    name = display.encode() if display else None
    return lib.XOpenDisplay(name)


def _report(message: str) -> None:
    global _REPORTED
    if _REPORTED:
        return
    _REPORTED = True
    print(f"boot splash skipped: {message}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    display = args[0] if args else None
    return 0 if paint_splash(display) else 1


if __name__ == "__main__":
    raise SystemExit(main())
