"""Bot faces for the Agent and Squad nodes — body polygon, capsule eyes, halo.

Ported from ``examples/grokbot_emoticon.py`` without the vacuum tube: no glass
envelope, no base, no pins. A face sits directly on the node background.

The module is split in two layers so the math can be tested without a display.
The shape, palette, gaze and huddle helpers are pure — no ``dpg`` call, no
cached pixels. Only ``FaceSprite`` and ``ClusterSprite`` touch ``dpg``, and they
split the work in two: ``build()`` creates the draw items once inside a drawlist
the host owns, tagged ``{tag}:{part}``; ``paint()`` reconfigures them for a body
of radius ``r`` centered on ``(cx, cy)`` in drawlist-LOCAL pixels, in about six
``configure_item`` calls.

The canvas rescales the drawlist widget on wheel-zoom, so ``paint`` takes fresh
geometry every frame and a sprite never remembers where it was.
"""

from __future__ import annotations

import math
import random

import dearpygui.dearpygui as dpg

SHAPES: tuple[str, ...] = (
    "circle", "pebble", "hex", "wedge", "tablet", "teardrop", "cloud", "squircle", "triangle",
)

# Costume, not chrome: candy Grok-Bot hues picked to read on NODE_BG (16,18,26).
COLORS: dict[str, tuple[int, int, int, int]] = {
    "violet": (186, 92, 232, 255),
    "cyan": (58, 206, 228, 255),
    "red": (244, 78, 92, 255),
    "yellow": (246, 202, 88, 255),
    "green": (82, 206, 118, 255),
    "orange": (255, 138, 46, 255),
    "blue": (72, 148, 250, 255),
    "pink": (236, 92, 184, 255),
    "teal": (42, 190, 168, 255),
    "indigo": (116, 104, 240, 255),
}

DEFAULT_SHAPE = "circle"
DEFAULT_COLOR = "violet"
FACE_PX = 64
FACE_R = 22.0

# Eyes are ink and never glow. Warmer than chrome INK so they read on candy.
EYE_INK: tuple[int, int, int, int] = (22, 18, 26, 255)
GLINT: tuple[int, int, int, int] = (255, 255, 255, 58)
CLEAR: tuple[int, int, int, int] = (0, 0, 0, 0)

MAX_CLUSTER = 6
HALO_SLEEP_ALPHA = 18.0
HALO_ROOM = 1.28  # outermost halo pixel, in radii; the host box clips at 1.3

_PARTS: tuple[str, ...] = ("halo", "body", "eye_l", "eye_r", "glint")
_EYE_SPREAD: dict[str, float] = {
    "tablet": 0.30, "pebble": 0.26, "cloud": 0.26, "teardrop": 0.20, "wedge": 0.21,
    "triangle": 0.20,
}
_EYE_DROP: dict[str, float] = {
    "circle": 0.02, "pebble": 0.00, "hex": 0.06, "wedge": 0.16, "tablet": 0.02,
    "teardrop": 0.22, "cloud": 0.10, "squircle": 0.04, "triangle": 0.18,
}
_GLINT_AT: dict[str, tuple[float, float]] = {
    "teardrop": (-0.26, -0.22), "wedge": (-0.22, -0.12), "triangle": (-0.20, -0.08),
}
_EXTENTS: dict[str, float] = {}


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def _rgba(color: tuple[int, int, int, int], alpha: float) -> tuple[int, int, int, int]:
    return (color[0], color[1], color[2], int(_clamp(alpha, 0.0, 255.0)))


def _center(pts: list[list[float]], cx: float, cy: float) -> list[list[float]]:
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    mx, my = 0.5 * (min(xs) + max(xs)), 0.5 * (min(ys) + max(ys))
    return [[p[0] - mx + cx, p[1] - my + cy] for p in pts]


def _tilt(pts: list[list[float]], cx: float, cy: float, ang: float) -> list[list[float]]:
    if abs(ang) < 1e-5:
        return pts
    ct, st = math.cos(ang), math.sin(ang)
    return [[cx + ct * (x - cx) - st * (y - cy), cy + st * (x - cx) + ct * (y - cy)]
            for x, y in pts]


def _norm(x: float, y: float) -> tuple[float, float]:
    mag = math.hypot(x, y) or 1.0
    return x / mag, y / mag


def round_polygon(verts: list[list[float]], radius: float, steps: int = 6) -> list[list[float]]:
    n = len(verts)
    out: list[list[float]] = []
    for i in range(n):
        p0, p1, p2 = verts[(i - 1) % n], verts[i], verts[(i + 1) % n]
        v1x, v1y = _norm(p0[0] - p1[0], p0[1] - p1[1])
        v2x, v2y = _norm(p2[0] - p1[0], p2[1] - p1[1])
        d1 = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        d2 = math.hypot(p1[0] - p2[0], p1[1] - p2[1])
        r = min(radius, d1 * 0.42, d2 * 0.42)
        ax, ay = p1[0] + v1x * r, p1[1] + v1y * r
        bx, by = p1[0] + v2x * r, p1[1] + v2y * r
        for k in range(steps):
            t = k / steps
            u = 1.0 - t
            out.append([
                u * u * ax + 2.0 * u * t * p1[0] + t * t * bx,
                u * u * ay + 2.0 * u * t * p1[1] + t * t * by,
            ])
    return out


def regular_poly(cx: float, cy: float, r: float, sides: int, rot: float) -> list[list[float]]:
    step = 2.0 * math.pi / sides
    return [[cx + r * math.cos(rot + step * i), cy + r * math.sin(rot + step * i)]
            for i in range(sides)]


def circle_points(cx: float, cy: float, r: float, n: int = 48) -> list[list[float]]:
    step = 2.0 * math.pi / n
    return [[cx + r * math.cos(step * i), cy + r * math.sin(step * i)] for i in range(n)]


def pebble_points(cx: float, cy: float, rx: float, ry: float, n: int = 48) -> list[list[float]]:
    pts: list[list[float]] = []
    for i in range(n):
        t = 2.0 * math.pi * i / n
        wobble = 1.0 + 0.10 * math.sin(2.0 * t + 0.4) + 0.05 * math.cos(3.0 * t)
        pts.append([cx + rx * wobble * math.cos(t), cy + ry * wobble * math.sin(t)])
    return _center(pts, cx, cy)


def teardrop_points(cx: float, cy: float, s: float, n: int = 56) -> list[list[float]]:
    apex_y, bulb_y, br = -1.02 * s, 0.22 * s, 0.70 * s
    alpha = math.asin(_clamp(br / (bulb_y - apex_y), 0.0, 0.99))
    start, end = -math.pi / 2.0 - alpha, -math.pi / 2.0 + alpha - 2.0 * math.pi
    local: list[list[float]] = [[0.0, apex_y]]
    for i in range(n - 1):
        th = start + (end - start) * i / (n - 2)
        local.append([br * math.cos(th), bulb_y + br * math.sin(th)])
    return _center([[cx + x, cy + y] for x, y in local], cx, cy)


def cloud_points(cx: float, cy: float, s: float, n: int = 64) -> list[list[float]]:
    blobs = ((-0.50 * s, 0.10 * s, 0.40 * s), (0.50 * s, 0.10 * s, 0.40 * s),
             (0.00 * s, -0.42 * s, 0.38 * s), (0.00 * s, 0.18 * s, 0.58 * s))
    pts: list[list[float]] = []
    for i in range(n):
        t = 2.0 * math.pi * i / n
        dx, dy = math.cos(t), math.sin(t)
        rmax = 0.0
        for ox, oy, cr in blobs:
            dot = dx * ox + dy * oy
            disc = dot * dot - (ox * ox + oy * oy - cr * cr)
            if disc >= 0.0:
                rmax = max(rmax, dot + math.sqrt(disc))
        pts.append([cx + dx * rmax, cy + dy * rmax])
    return _center(pts, cx, cy)


def hex_points(cx: float, cy: float, r: float) -> list[list[float]]:
    return round_polygon(regular_poly(cx, cy, r, 6, -math.pi / 2.0), r * 0.16)


def triangle_points(cx: float, cy: float, r: float) -> list[list[float]]:
    pts = round_polygon(regular_poly(cx, cy, r * 1.08, 3, -math.pi / 2.0), r * 0.28)
    return _center(pts, cx, cy)


def wedge_points(cx: float, cy: float, r: float) -> list[list[float]]:
    """A squat rounded triangle pointing up — softer and wider than ``triangle``."""
    base = regular_poly(0.0, 0.0, r * 1.05, 3, -math.pi / 2.0)
    verts = [[cx + x * 1.12, cy + y * 0.92] for x, y in base]
    return _center(round_polygon(verts, r * 0.40, steps=8), cx, cy)


def tablet_points(cx: float, cy: float, r: float) -> list[list[float]]:
    """A wide rounded rectangle, roughly 1.25:0.9 — reads as a pill."""
    rx, ry = r * 1.12, r * 0.80
    verts = [[cx - rx, cy - ry], [cx + rx, cy - ry], [cx + rx, cy + ry], [cx - rx, cy + ry]]
    return round_polygon(verts, ry * 0.70, steps=10)


def squircle_points(cx: float, cy: float, r: float, n: int = 48) -> list[list[float]]:
    exp = 2.0 / 5.0
    pts: list[list[float]] = []
    for i in range(n):
        t = 2.0 * math.pi * i / n
        c, s = math.cos(t), math.sin(t)
        pts.append([
            cx + r * math.copysign(abs(c) ** exp, c),
            cy + r * math.copysign(abs(s) ** exp, s),
        ])
    return pts


def color_rgba(name: str) -> tuple[int, int, int, int]:
    return COLORS.get(str(name or "").strip().lower(), COLORS[DEFAULT_COLOR])


def normalize_shape(name: str) -> str:
    key = str(name or "").strip().lower()
    return key if key in SHAPES else DEFAULT_SHAPE


def shape_points(shape: str, cx: float, cy: float, r: float) -> list[list[float]]:
    key = normalize_shape(shape)
    if key == "pebble":
        return pebble_points(cx, cy, r * 1.12, r * 0.86)
    if key == "hex":
        return hex_points(cx, cy, r * 0.98)
    if key == "wedge":
        return wedge_points(cx, cy, r)
    if key == "tablet":
        return tablet_points(cx, cy, r)
    if key == "teardrop":
        return teardrop_points(cx, cy, r)
    if key == "cloud":
        return cloud_points(cx, cy, r * 1.06)
    if key == "squircle":
        return squircle_points(cx, cy, r * 0.96)
    if key == "triangle":
        return triangle_points(cx, cy, r)
    return circle_points(cx, cy, r)


def _shape_extent(shape: str) -> float:
    """Farthest body point from the center, in radii. Cached, pure."""
    key = normalize_shape(shape)
    hit = _EXTENTS.get(key)
    if hit is None:
        hit = max(math.hypot(x, y) for x, y in shape_points(key, 0.0, 0.0, 1.0))
        _EXTENTS[key] = hit
    return hit


def eye_geometry(shape: str, r: float) -> tuple[float, float, float]:
    """``(spread, eye_rx, eye_ry)`` for a body of radius ``r``, eyes fully open."""
    return _EYE_SPREAD.get(normalize_shape(shape), 0.24) * r, r * 0.10, r * 0.22


def eye_offset_y(shape: str, r: float) -> float:
    """Downward shift of the eye pair — narrow shapes look out from lower down."""
    return _EYE_DROP.get(normalize_shape(shape), 0.02) * r


def fmt_tokens(n: int) -> str:
    try:
        value = int(n)
    except (TypeError, ValueError):
        return "0"
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value < 1000:
        return f"{sign}{value}"
    for unit, size in (("k", 1_000), ("M", 1_000_000), ("B", 1_000_000_000)):
        scaled = value / size
        if scaled < 999.5 or size == 1_000_000_000:
            if scaled < 9.95:
                text = f"{scaled:.1f}".rstrip("0").rstrip(".")
            else:
                text = f"{round(scaled):d}"
            return f"{sign}{text}{unit}"
    return f"{sign}{value}"


def _disk_sample(rng: random.Random) -> tuple[float, float]:
    ang = rng.uniform(0.0, 2.0 * math.pi)
    mag = math.sqrt(rng.random())
    return mag * math.cos(ang), mag * math.sin(ang) * 0.7


class Gaze:
    """Smooth eye follow, idle glances and blinks. One per face."""

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.x = 0.0
        self.y = 0.0
        self.tx = 0.0
        self.ty = 0.0
        self.blink = 0.0
        self._next_glance = rng.uniform(0.1, 1.4)
        self._next_blink = rng.uniform(1.2, 3.5)
        self._blink_t = 0.0
        self._blinking = False
        self._double = False

    def update(self, dt: float, now: float, follow: tuple[float, float] | None) -> None:
        if follow is not None:
            self.tx, self.ty = follow
        elif now >= self._next_glance:
            if self.rng.random() < 0.30:
                self.tx, self.ty = 0.0, 0.0
            else:
                self.tx, self.ty = _disk_sample(self.rng)
            self._next_glance = now + self.rng.uniform(0.6, 2.2)

        k = 1.0 - math.exp(-dt * 8.0)
        self.x += (self.tx - self.x) * k
        self.y += (self.ty - self.y) * k

        if self._blinking:
            self._blink_t += dt
            close, hold, open_ = 0.06, 0.03, 0.08
            span = close + hold + open_
            if self._blink_t < close:
                self.blink = self._blink_t / close
            elif self._blink_t < close + hold:
                self.blink = 1.0
            elif self._blink_t < span:
                self.blink = 1.0 - (self._blink_t - close - hold) / open_
            elif self._double:
                self._double = False
                self._blink_t = 0.0
            else:
                self._blinking = False
                self.blink = 0.0
                self._next_blink = now + self.rng.uniform(2.2, 5.5)
        elif now >= self._next_blink:
            self._blinking = True
            self._blink_t = 0.0
            self._double = self.rng.random() < 0.16
            self.blink = 0.0
        else:
            self.blink = 0.0


def follow_vector(
    face_xy: tuple[float, float],
    mouse_xy: tuple[float, float],
    r: float,
    *,
    reach: float = 6.0,
) -> tuple[float, float]:
    """Normalized gaze target toward the mouse, saturating at ``reach * r`` pixels."""
    span = abs(r * reach) or 1.0
    dx = (mouse_xy[0] - face_xy[0]) / span
    dy = (mouse_xy[1] - face_xy[1]) / span
    mag = math.hypot(dx, dy)
    if mag > 1.0:
        dx, dy = dx / mag, dy / mag
    return _clamp(dx, -1.0, 1.0) * 0.70, _clamp(dy, -1.0, 1.0) * 0.58


def mouse_screen() -> tuple[float, float] | None:
    """Mouse in viewport pixels, or ``None`` when it is offscreen or unreadable."""
    try:
        mx, my = dpg.get_mouse_pos(local=False)
    except Exception:  # noqa: BLE001 - no context, no viewport, or no mouse yet
        return None
    if mx < 0.0 or my < 0.0:
        return None
    return float(mx), float(my)


def item_screen_origin(tag: str) -> tuple[float, float] | None:
    """Top-left of an item in viewport pixels, or ``None`` before it is drawn."""
    try:
        if not dpg.does_item_exist(tag):
            return None
        x, y = dpg.get_item_rect_min(tag)
    except Exception:  # noqa: BLE001 - item exists but is not laid out yet
        return None
    if x <= 0.0 and y <= 0.0:
        return None
    return float(x), float(y)


def _capsule(tag: str, cx: float, cy: float, rx: float, ry: float) -> None:
    dpg.configure_item(tag, pmin=(cx - rx, cy - ry), pmax=(cx + rx, cy + ry), rounding=min(rx, ry))


class FaceSprite:
    """One bot face drawn into an existing drawlist. Tags items ``{tag}:{part}``."""

    def __init__(self, drawlist: str, tag: str, *, shape: str, color: str, seed: int) -> None:
        self.drawlist = drawlist
        self.tag = tag
        self.shape = normalize_shape(shape)
        self.color = str(color or "").strip().lower() or DEFAULT_COLOR
        self.seed = int(seed)
        self._phase = (self.seed % 17) * 0.37

    def _part(self, part: str) -> str:
        return f"{self.tag}:{part}"

    def build(self) -> None:
        if dpg.does_item_exist(self._part("body")):
            return
        rgba = color_rgba(self.color)
        seed_pts = shape_points(self.shape, 0.0, 0.0, 1.0)
        dpg.draw_polygon(seed_pts, color=_rgba(rgba, HALO_SLEEP_ALPHA), fill=CLEAR, thickness=2.0,
                         tag=self._part("halo"), parent=self.drawlist)
        dpg.draw_polygon(seed_pts, color=rgba, fill=rgba, thickness=1.0,
                         tag=self._part("body"), parent=self.drawlist)
        for part in ("eye_l", "eye_r"):
            dpg.draw_rectangle((0.0, 0.0), (1.0, 1.0), color=EYE_INK, fill=EYE_INK, rounding=0.5,
                               thickness=1.0, tag=self._part(part), parent=self.drawlist)
        dpg.draw_rectangle((0.0, 0.0), (1.0, 1.0), color=CLEAR, fill=GLINT, rounding=0.5,
                           thickness=0.0, tag=self._part("glint"), parent=self.drawlist)

    def paint(self, cx: float, cy: float, r: float, *, gaze: Gaze, glow: float, now: float,
              tilt: float = 0.0) -> None:
        if not dpg.does_item_exist(self._part("body")):
            return
        rgba = color_rgba(self.color)
        fy = cy + min(1.6, r * 0.05) * math.sin(now * 2.05 + self._phase)
        body = _tilt(shape_points(self.shape, cx, fy, r), cx, fy, tilt + gaze.x * 0.06)
        dpg.configure_item(self._part("body"), points=body)

        ring = max(1.5, r * 0.16)
        grow = _clamp((HALO_ROOM * r - ring * 0.5) / max(1e-6, _shape_extent(self.shape) * r),
                      1.0, 1.18)
        pulse = 0.5 + 0.5 * math.sin(now * 2.4 + self._phase * 0.7)
        alpha = HALO_SLEEP_ALPHA + _clamp(glow, 0.0, 1.0) * (22.0 + 50.0 * pulse)
        dpg.configure_item(
            self._part("halo"),
            points=[[cx + (x - cx) * grow, fy + (y - fy) * grow] for x, y in body],
            color=_rgba(rgba, alpha),
            thickness=ring,
        )

        spread, eye_rx, eye_ry = eye_geometry(self.shape, r)
        openness = max(0.14, 1.0 - _clamp(gaze.blink, 0.0, 1.0))
        ex = cx + gaze.x * r * 0.07
        ey = fy + eye_offset_y(self.shape, r) + gaze.y * r * 0.05
        _capsule(self._part("eye_l"), ex - spread, ey, eye_rx, eye_ry * openness)
        _capsule(self._part("eye_r"), ex + spread, ey, eye_rx, eye_ry * openness)

        gx, gy = _GLINT_AT.get(self.shape, (-0.42, -0.44))
        dot = max(0.8, r * 0.11)
        _capsule(self._part("glint"), cx + gx * r, fy + gy * r, dot * 1.1, dot * 0.8)

    def set_look(self, shape: str, color: str) -> None:
        self.shape = normalize_shape(shape)
        self.color = str(color or "").strip().lower() or DEFAULT_COLOR
        body = self._part("body")
        if dpg.does_item_exist(body):
            rgba = color_rgba(self.color)
            dpg.configure_item(body, color=rgba, fill=rgba)

    def destroy(self) -> None:
        for part in _PARTS:
            tag = self._part(part)
            if dpg.does_item_exist(tag):
                dpg.delete_item(tag)


# Seats in radii, back row first so the front row draws over it.
_HUDDLE: dict[int, tuple[tuple[float, float, float], ...]] = {
    1: ((0.00, 0.00, 1.00),),
    2: ((-0.42, 0.04, 0.98), (0.42, 0.04, 0.98)),
    3: ((0.00, -0.22, 0.84), (-0.42, 0.10, 0.98), (0.42, 0.10, 0.98)),
    4: ((-0.30, -0.28, 0.82), (0.30, -0.28, 0.82), (-0.46, 0.14, 0.94), (0.46, 0.14, 0.94)),
    5: ((-0.34, -0.30, 0.78), (0.34, -0.30, 0.78), (-0.56, 0.12, 0.84), (0.00, 0.20, 0.88),
        (0.56, 0.12, 0.84)),
    6: ((-0.54, -0.30, 0.74), (0.00, -0.36, 0.74), (0.54, -0.30, 0.74), (-0.58, 0.14, 0.80),
        (0.00, 0.22, 0.82), (0.58, 0.14, 0.80)),
}


def cluster_layout(n: int, r: float) -> list[tuple[float, float, float]]:
    """``[(dx, dy, scale)]`` from the cluster center for ``n`` faces of radius ``r``."""
    rows = _HUDDLE.get(max(0, min(MAX_CLUSTER, int(n))))
    if not rows:
        return []
    return [(dx * r, dy * r, scale) for dx, dy, scale in rows]


class ClusterSprite:
    """A huddle of 2..6 small faces for the Squad node, drawn into one drawlist."""

    def __init__(self, drawlist: str, tag: str, looks: list[tuple[str, str]], *,
                 seed: int) -> None:
        self.drawlist = drawlist
        self.tag = tag
        self.seed = int(seed)
        self.faces: list[FaceSprite] = []
        self._idle: list[Gaze] = []
        self._seat(looks)

    def _seat(self, looks: list[tuple[str, str]]) -> None:
        trimmed = list(looks)[:MAX_CLUSTER]
        self.faces = [
            FaceSprite(self.drawlist, f"{self.tag}:f{i}", shape=shape, color=color,
                       seed=self.seed * 31 + i * 7)
            for i, (shape, color) in enumerate(trimmed)
        ]
        self._idle = [Gaze(random.Random(self.seed * 61 + i * 13)) for i in range(len(self.faces))]

    def build(self) -> None:
        for face in self.faces:
            face.build()

    def paint(self, cx: float, cy: float, r: float, *, gazes: list[Gaze], glow: float,
              now: float) -> None:
        for i, (face, seat) in enumerate(zip(self.faces, cluster_layout(len(self.faces), r))):
            dx, dy, scale = seat
            gaze = gazes[i] if i < len(gazes) and gazes[i] is not None else self._idle[i]
            face.paint(cx + dx, cy + dy, r * scale, gaze=gaze, glow=glow, now=now,
                       tilt=0.05 * math.sin(now * 1.3 + i * 1.7))

    def set_looks(self, looks: list[tuple[str, str]]) -> None:
        trimmed = list(looks)[:MAX_CLUSTER]
        if len(trimmed) == len(self.faces):
            for face, (shape, color) in zip(self.faces, trimmed):
                face.set_look(shape, color)
            return
        self.destroy()
        self._seat(trimmed)
        self.build()

    def destroy(self) -> None:
        for face in self.faces:
            face.destroy()
