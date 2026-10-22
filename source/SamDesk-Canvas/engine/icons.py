"""Icon textures for the Catalog panel.

Every catalog FE entry gets a Dear PyGui texture. A loadable ``FeSpec.icon``
file wins. An empty or invalid path is drawn here: an ink tile and a mark
for that node name, so the palette can be read without opening a tooltip.
"""

from __future__ import annotations

import logging
import math
from typing import Callable

from samdesk_contracts.chrome import (
    COLOR,
    GATE,
    NODE_BG,
    PAPER,
    SIGNAL,
    costume_for,
)

logger = logging.getLogger(__name__)

ICON_PX = 48
_REGISTRY_TAG = "catalog_icon_texture_registry"
_CACHE: dict[str, int | str] = {}

_Color = tuple[int, int, int, int]
_Mark = Callable[["_Icon", _Color, _Color, str], None]


class _Icon:
    def __init__(self, size: int) -> None:
        self.size = size
        self.px = [NODE_BG] * (size * size)

    def set(self, x: int, y: int, color: _Color) -> None:
        if 0 <= x < self.size and 0 <= y < self.size:
            self.px[y * self.size + x] = color

    def disc(self, cx: float, cy: float, radius: float, color: _Color) -> None:
        if radius <= 0:
            return
        r2 = radius * radius
        x0 = max(0, int(cx - radius))
        x1 = min(self.size - 1, int(cx + radius) + 1)
        y0 = max(0, int(cy - radius))
        y1 = min(self.size - 1, int(cy + radius) + 1)
        for y in range(y0, y1 + 1):
            dy = y + 0.5 - cy
            for x in range(x0, x1 + 1):
                dx = x + 0.5 - cx
                if dx * dx + dy * dy <= r2:
                    self.set(x, y, color)

    def fill_rect(self, x0: int, y0: int, x1: int, y1: int, color: _Color) -> None:
        for y in range(y0, y1):
            for x in range(x0, x1):
                self.set(x, y, color)

    def round_rect(self, inset: int, radius: int, color: _Color) -> None:
        self.round_inset(inset, inset, self.size - inset, self.size - inset, radius, color)

    def round_inset(
        self,
        left: int,
        top: int,
        right: int,
        bottom: int,
        radius: int,
        color: _Color,
    ) -> None:
        """Fill a rounded box. ``right`` and ``bottom`` are exclusive."""
        x1, y1 = right - 1, bottom - 1
        for y in range(top, bottom):
            for x in range(left, right):
                if _inside_round(x, y, left, top, x1, y1, radius):
                    self.set(x, y, color)

    def line(self, x0: float, y0: float, x1: float, y1: float, color: _Color, width: float = 2.0) -> None:
        steps = int(max(abs(x1 - x0), abs(y1 - y0)) * 2) + 1
        radius = width / 2
        for i in range(steps + 1):
            t = i / steps
            self.disc(x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, radius, color)

    def polyline(self, points: list[tuple[float, float]], color: _Color, width: float = 2.0) -> None:
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            self.line(x0, y0, x1, y1, color, width)

    def ring(self, cx: float, cy: float, radius: float, color: _Color, thickness: float) -> None:
        self.disc(cx, cy, radius, color)
        self.disc(cx, cy, max(0.6, radius - thickness), NODE_BG)

    def tri(self, a: tuple[float, float], b: tuple[float, float], c: tuple[float, float], color: _Color) -> None:
        xs = (a[0], b[0], c[0])
        ys = (a[1], b[1], c[1])
        minx, maxx = int(min(xs)), int(max(xs)) + 1
        miny, maxy = int(min(ys)), int(max(ys)) + 1
        area = _edge(a, b, c)
        if area == 0:
            return
        for y in range(miny, maxy):
            for x in range(minx, maxx):
                p = (x + 0.5, y + 0.5)
                w0, w1, w2 = _edge(b, c, p), _edge(c, a, p), _edge(a, b, p)
                inside = w0 >= 0 and w1 >= 0 and w2 >= 0 if area > 0 else w0 <= 0 and w1 <= 0 and w2 <= 0
                if inside:
                    self.set(x, y, color)

    def floats(self) -> list[float]:
        out: list[float] = []
        for r, g, b, a in self.px:
            out.extend((r / 255.0, g / 255.0, b / 255.0, a / 255.0))
        return out


def _edge(p: tuple[float, float], q: tuple[float, float], r: tuple[float, float]) -> float:
    return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])


def _channel(value: int) -> float:
    u = value / 255.0
    if u <= 0.04045:
        return u / 12.92
    return ((u + 0.055) / 1.055) ** 2.4


def _contrast(a: _Color, b: _Color) -> float:
    la = 0.2126 * _channel(a[0]) + 0.7152 * _channel(a[1]) + 0.0722 * _channel(a[2])
    lb = 0.2126 * _channel(b[0]) + 0.7152 * _channel(b[1]) + 0.0722 * _channel(b[2])
    hi, lo = (la, lb) if la >= lb else (lb, la)
    return (hi + 0.05) / (lo + 0.05)


def _mix(color: _Color, t: float) -> _Color:
    return (
        int(color[0] + (PAPER[0] - color[0]) * t),
        int(color[1] + (PAPER[1] - color[1]) * t),
        int(color[2] + (PAPER[2] - color[2]) * t),
        255,
    )


def _on_ink(color: _Color, minimum: float = 3.0) -> _Color:
    """Lighten a costume color until it reads on the ink tile.

    Git, Agent, and Squad hover colors sit under 3:1 on ``NODE_BG``, so commit
    dots and heads disappear into the tile. Marks drawn on ``PAPER`` keep the
    original color when it already clears the floor.
    """
    if _contrast(color, NODE_BG) >= minimum:
        return color
    lo, hi = 0.0, 1.0
    for _ in range(16):
        mid = (lo + hi) / 2
        if _contrast(_mix(color, mid), NODE_BG) >= minimum:
            hi = mid
        else:
            lo = mid
    mixed = _mix(color, hi)
    if _contrast(mixed, NODE_BG) < minimum:
        mixed = _mix(color, min(1.0, hi + 0.05))
    return mixed


def _inside_round(x: int, y: int, left: int, top: int, right: int, bottom: int, radius: int) -> bool:
    if x < left or x > right or y < top or y > bottom:
        return False
    if left + radius <= x <= right - radius or top + radius <= y <= bottom - radius:
        return True
    corners = (
        (left + radius, top + radius),
        (right - radius, top + radius),
        (left + radius, bottom - radius),
        (right - radius, bottom - radius),
    )
    return any((x - cx) ** 2 + (y - cy) ** 2 <= radius**2 for cx, cy in corners)


def _cloud(icon: _Icon, cx: float, cy: float, color: _Color, scale: float = 1.0) -> None:
    # Left puff bottom matches the flat base (cy + 6*scale). A larger radius
    # leaves a one-pixel drip under the cloud.
    icon.disc(cx - 6 * scale, cy + 1 * scale, 5 * scale, color)
    icon.disc(cx + 6 * scale, cy + 1 * scale, 4.6 * scale, color)
    icon.disc(cx, cy - 3 * scale, 6.2 * scale, color)
    icon.fill_rect(int(cx - 8 * scale), int(cy + 1 * scale), int(cx + 9 * scale), int(cy + 6 * scale), color)


def _bust(icon: _Icon, x: float, y: float, mark: _Color, accent: _Color, scale: float = 1.0) -> None:
    icon.fill_rect(int(x - 7 * scale), int(y + 6 * scale), int(x + 7 * scale), int(y + 16 * scale), mark)
    icon.disc(x, y + 8 * scale, 7 * scale, mark)
    icon.disc(x, y, 4.2 * scale, accent)


def _git(icon: _Icon, mark: _Color, accent: _Color, _name: str) -> None:
    icon.line(17, 34, 17, 13, mark, 2.2)
    icon.line(17, 24, 32, 13, mark, 2.2)
    icon.disc(17, 34, 3.3, accent)
    icon.disc(17, 13, 3.3, PAPER)
    icon.disc(32, 13, 3.3, accent)


def _folder(icon: _Icon, mark: _Color, accent: _Color, _name: str) -> None:
    icon.round_inset(10, 12, 23, 19, 2, accent)
    icon.round_inset(10, 16, 38, 36, 3, mark)
    icon.fill_rect(10, 20, 38, 22, accent)


def _pulse(icon: _Icon, _mark: _Color, accent: _Color, _name: str) -> None:
    icon.polyline(
        [(9, 25), (17, 25), (21, 25), (25, 12), (29, 38), (33, 25), (39, 25)],
        accent,
        2.3,
    )


def _cloud_factory(icon: _Icon, mark: _Color, accent: _Color, _name: str) -> None:
    _cloud(icon, 24, 17, mark, 1.0)
    for x in (14, 21, 28):
        icon.fill_rect(x, 26, x + 6, 38, accent)
        icon.fill_rect(x + 2, 22, x + 4, 27, mark)


def _cloud_remote(icon: _Icon, mark: _Color, accent: _Color, _name: str) -> None:
    icon.round_inset(11, 18, 37, 36, 3, mark)
    icon.round_inset(14, 21, 34, 32, 2, NODE_BG)
    icon.fill_rect(20, 36, 28, 38, mark)
    icon.disc(24, 26, 2.4, accent)
    _cloud(icon, 24, 12, accent, 0.55)


def _agent(icon: _Icon, mark: _Color, accent: _Color, _name: str) -> None:
    _bust(icon, 24, 15, mark, accent, 1.35)


def _squad(icon: _Icon, mark: _Color, accent: _Color, _name: str) -> None:
    # scale 0.85 at x = 12, 24, 36 made the shoulder discs touch, so three
    # people rendered as one body.
    for x in (13, 24, 35):
        _bust(icon, x, 20, mark, accent, 0.62)


def _scheduler(icon: _Icon, mark: _Color, accent: _Color, _name: str) -> None:
    for index, y in enumerate((14, 22, 30)):
        icon.round_inset(12, y, 36, y + 6, 1, mark if index < 2 else accent)
        icon.fill_rect(15, y + 2, 20, y + 4, NODE_BG)


def _work_dispatcher(icon: _Icon, mark: _Color, accent: _Color, _name: str) -> None:
    icon.round_inset(14, 10, 36, 38, 3, mark)
    for y in (16, 24, 32):
        icon.disc(14, y, 2.3, NODE_BG)
    icon.line(19, 24, 30, 24, accent, 2.2)
    icon.line(25, 19, 31, 24, accent, 2.2)
    icon.line(25, 29, 31, 24, accent, 2.2)


def _auto_integrate(icon: _Icon, mark: _Color, accent: _Color, _name: str) -> None:
    icon.line(13, 13, 24, 25, mark, 2.4)
    icon.line(35, 13, 24, 25, mark, 2.4)
    icon.line(24, 25, 24, 33, accent, 2.4)
    icon.tri((18, 31), (30, 31), (24, 38), accent)


def _pr_manager(icon: _Icon, mark: _Color, accent: _Color, _name: str) -> None:
    icon.ring(16, 14, 4.6, mark, 1.8)
    icon.line(16, 19, 16, 34, mark, 2.2)
    icon.disc(16, 36, 2.6, accent)
    icon.line(16, 27, 30, 16, accent, 2.2)
    icon.tri((26, 12), (26, 20), (34, 16), accent)


def _oscillator(icon: _Icon, _mark: _Color, accent: _Color, _name: str) -> None:
    points: list[tuple[float, float]] = []
    for i in range(29):
        x = 10 + i
        y = 24 + math.sin(i / 28 * math.tau * 1.5) * 10
        points.append((x, y))
    icon.polyline(points, accent, 2.2)


def _chroma(icon: _Icon, _mark: _Color, _accent: _Color, _name: str) -> None:
    icon.disc(15, 30, 6.2, COLOR)
    icon.disc(33, 30, 6.2, GATE)
    icon.disc(24, 17, 6.2, SIGNAL)


def _stage(icon: _Icon, mark: _Color, accent: _Color, _name: str) -> None:
    icon.round_inset(9, 12, 39, 33, 3, mark)
    icon.round_inset(12, 15, 36, 30, 2, NODE_BG)
    icon.tri((20, 18), (20, 27), (30, 22.5), accent)
    icon.fill_rect(16, 35, 32, 37, accent)


# 5×7 bitmaps, top row first. Unknown nodes get a monogram instead of a blank tile.
_FONT: dict[str, tuple[int, ...]] = {
    "A": (0b01110, 0b10001, 0b10001, 0b11111, 0b10001, 0b10001, 0b10001),
    "B": (0b11110, 0b10001, 0b10001, 0b11110, 0b10001, 0b10001, 0b11110),
    "C": (0b01111, 0b10000, 0b10000, 0b10000, 0b10000, 0b10000, 0b01111),
    "D": (0b11110, 0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b11110),
    "E": (0b11111, 0b10000, 0b10000, 0b11110, 0b10000, 0b10000, 0b11111),
    "F": (0b11111, 0b10000, 0b10000, 0b11110, 0b10000, 0b10000, 0b10000),
    "G": (0b01111, 0b10000, 0b10000, 0b10011, 0b10001, 0b10001, 0b01111),
    "H": (0b10001, 0b10001, 0b10001, 0b11111, 0b10001, 0b10001, 0b10001),
    "I": (0b01110, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100, 0b01110),
    "J": (0b00111, 0b00010, 0b00010, 0b00010, 0b00010, 0b10010, 0b01100),
    "K": (0b10001, 0b10010, 0b10100, 0b11000, 0b10100, 0b10010, 0b10001),
    "L": (0b10000, 0b10000, 0b10000, 0b10000, 0b10000, 0b10000, 0b11111),
    "M": (0b10001, 0b11011, 0b10101, 0b10101, 0b10001, 0b10001, 0b10001),
    "N": (0b10001, 0b11001, 0b10101, 0b10011, 0b10001, 0b10001, 0b10001),
    "O": (0b01110, 0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b01110),
    "P": (0b11110, 0b10001, 0b10001, 0b11110, 0b10000, 0b10000, 0b10000),
    "Q": (0b01110, 0b10001, 0b10001, 0b10001, 0b10101, 0b10010, 0b01101),
    "R": (0b11110, 0b10001, 0b10001, 0b11110, 0b10100, 0b10010, 0b10001),
    "S": (0b01111, 0b10000, 0b10000, 0b01110, 0b00001, 0b00001, 0b11110),
    "T": (0b11111, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100),
    "U": (0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b01110),
    "V": (0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b01010, 0b00100),
    "W": (0b10001, 0b10001, 0b10001, 0b10101, 0b10101, 0b10101, 0b01010),
    "X": (0b10001, 0b10001, 0b01010, 0b00100, 0b01010, 0b10001, 0b10001),
    "Y": (0b10001, 0b10001, 0b01010, 0b00100, 0b00100, 0b00100, 0b00100),
    "Z": (0b11111, 0b00001, 0b00010, 0b00100, 0b01000, 0b10000, 0b11111),
    "0": (0b01110, 0b10001, 0b10011, 0b10101, 0b11001, 0b10001, 0b01110),
    "1": (0b00100, 0b01100, 0b00100, 0b00100, 0b00100, 0b00100, 0b01110),
    "2": (0b01110, 0b10001, 0b00001, 0b00010, 0b00100, 0b01000, 0b11111),
    "3": (0b11110, 0b00001, 0b00001, 0b01110, 0b00001, 0b00001, 0b11110),
    "4": (0b00010, 0b00110, 0b01010, 0b10010, 0b11111, 0b00010, 0b00010),
    "5": (0b11111, 0b10000, 0b10000, 0b11110, 0b00001, 0b00001, 0b11110),
    "6": (0b01110, 0b10000, 0b10000, 0b11110, 0b10001, 0b10001, 0b01110),
    "7": (0b11111, 0b00001, 0b00010, 0b00100, 0b01000, 0b01000, 0b01000),
    "8": (0b01110, 0b10001, 0b10001, 0b01110, 0b10001, 0b10001, 0b01110),
    "9": (0b01110, 0b10001, 0b10001, 0b01111, 0b00001, 0b00001, 0b01110),
}


def _monogram(icon: _Icon, _mark: _Color, accent: _Color, name: str) -> None:
    letters = "".join(ch for ch in (name or "").upper() if ch.isalnum())[:2] or "ND"
    scale = 4 if len(letters) == 1 else 3
    gap = scale
    width = len(letters) * 5 * scale + (len(letters) - 1) * gap
    height = 7 * scale
    x0 = (icon.size - width) // 2
    y0 = (icon.size - height) // 2
    for index, char in enumerate(letters):
        rows = _FONT.get(char)
        if rows is None:
            continue
        origin = x0 + index * (5 * scale + gap)
        for row, bits in enumerate(rows):
            for col in range(5):
                if bits & (1 << (4 - col)):
                    icon.fill_rect(
                        origin + col * scale,
                        y0 + row * scale,
                        origin + (col + 1) * scale,
                        y0 + (row + 1) * scale,
                        accent,
                    )


_MARKS: dict[str, _Mark] = {
    "git": _git,
    "folder": _folder,
    "pulse": _pulse,
    "cloud_factory": _cloud_factory,
    "cloud_remote": _cloud_remote,
    "agent": _agent,
    "squad": _squad,
    "work_dispatcher": _work_dispatcher,
    "scheduler": _scheduler,
    "auto_integrate": _auto_integrate,
    "pr_manager": _pr_manager,
    "oscillator": _oscillator,
    "chroma": _chroma,
    "stage": _stage,
}


def render_node_icon(name: str, size: int = ICON_PX) -> list[float]:
    """RGBA floats in ``[0, 1]`` for one catalog button.

    Known nodes get a mark (branch, pulse, cloud, person, …). Anything else
    gets a two-letter monogram in that node's costume color.
    """
    icon = _Icon(size)
    accent = _on_ink(costume_for(name or "").hover_color)
    icon.round_rect(1, 8, accent)
    icon.round_rect(3, 6, NODE_BG)
    _MARKS.get(name, _monogram)(icon, PAPER, accent, name)
    return icon.floats()


def _dpg():
    import dearpygui.dearpygui as dpg

    return dpg


def _ensure_registry() -> None:
    dpg = _dpg()
    if not dpg.does_item_exist(_REGISTRY_TAG):
        dpg.add_texture_registry(tag=_REGISTRY_TAG)


def _install_texture(tag: str, data: list[float], *, width: int, height: int) -> str:
    dpg = _dpg()
    _ensure_registry()
    if dpg.does_item_exist(tag):
        dpg.delete_item(tag)
    # A file load and a generated mark share this tag. Drop every cache entry
    # that still names it, or the next lookup returns the pixels just replaced.
    for key, value in list(_CACHE.items()):
        if value == tag:
            del _CACHE[key]
    dpg.add_static_texture(width, height, data, tag=tag, parent=_REGISTRY_TAG)
    return tag


def _generated_texture(name: str, tag_suffix: str) -> int | str:
    dpg = _dpg()
    cache_key = f"generated::{name}"
    existing = _CACHE.get(cache_key)
    if existing is not None and dpg.does_item_exist(existing):
        return existing
    tag = _install_texture(
        f"catalog_node_icon::{tag_suffix}",
        render_node_icon(name),
        width=ICON_PX,
        height=ICON_PX,
    )
    _CACHE[cache_key] = tag
    return tag


def get_icon_texture_for_path(
    path: str | None,
    *,
    tag_suffix: str,
    name: str | None = None,
) -> int | str:
    """Return a texture for an image path, or a generated mark for ``name``."""
    node = (name or "").strip() or tag_suffix.rsplit(":", 1)[-1]
    if path:
        dpg = _dpg()
        existing = _CACHE.get(path)
        if existing is not None and dpg.does_item_exist(existing):
            return existing
        from pathlib import Path

        if Path(path).is_file():
            _ensure_registry()
            try:
                width, height, _channels, data = dpg.load_image(path)
            except Exception:
                logger.warning(
                    "Failed to load icon %r (%s); drawing a generated mark",
                    path,
                    tag_suffix,
                )
            else:
                tag = _install_texture(
                    f"catalog_node_icon::{tag_suffix}",
                    data,
                    width=width,
                    height=height,
                )
                _CACHE[path] = tag
                return tag
    return _generated_texture(node, tag_suffix)
