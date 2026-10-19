"""Grok Bot faces sealed in little cylindrical vacuum tubes.

Candy-colored avatars float in empty glass envelopes — dome top, straight
sides, metal base, pins — with room to drift around. Hover to make every
face swim toward the cursor and look at it.

    python examples/grokbot_emoticon.py
"""

from __future__ import annotations

import math
import random
import sys
import time
from dataclasses import dataclass

import dearpygui.dearpygui as dpg

COLS = 3
TUBE_RX = 40.0
GLASS_TOP = -78.0
GLASS_BOT = 72.0
FACE_R = 15.5
CELL_W = 128
CELL_H = 226
PAD = 16
FACE_Y = 92.0
WIN_W = PAD * 2 + COLS * CELL_W
WIN_H = PAD * 2 + 3 * CELL_H + 4
TITLE_H = 36
LABEL_SIZE = 13

BG = (18, 16, 20, 255)
INK = (22, 18, 26, 255)
LABEL = (198, 196, 204, 255)
CLEAR = (0, 0, 0, 0)
GLASS_EDGE = (176, 200, 216, 160)
GLASS_SHEEN = (236, 246, 255, 42)
HIGHLIGHT = (255, 255, 255, 70)
HIGHLIGHT_HARD = (255, 255, 255, 115)
METAL = (142, 146, 152, 255)
METAL_DARK = (92, 96, 102, 255)
METAL_LIGHT = (198, 202, 208, 255)
METAL_LIP = (168, 172, 178, 255)
PIN = (118, 116, 110, 255)
PIN_TIP = (86, 84, 78, 255)
SHADOW = (0, 0, 0, 90)


@dataclass(frozen=True)
class Spec:
    shape: str
    color: tuple[int, int, int, int]
    name: str
    seed: int
    eye_y: float = 0.0  # extra downward shift of the eyes, in face radii


FACES: tuple[Spec, ...] = (
    Spec("circle", (186, 92, 232, 255), "Chief of Staff", 1, 0.02),
    Spec("teardrop", (47, 140, 250, 255), "EA", 2, 0.22),
    Spec("cloud", (62, 196, 90, 255), "Inbox Manager", 3, 0.10),
    Spec("hex", (28, 176, 154, 255), "Sales Outbound", 4, 0.06),
    Spec("circle", (154, 96, 54, 255), "Talent Scout", 5, 0.02),
    Spec("pebble", (255, 138, 46, 255), "Growth Marketer", 6, 0.00),
    Spec("circle", (244, 64, 108, 255), "Customer Support", 7, 0.02),
    Spec("triangle", (236, 72, 184, 255), "Expense Manager", 8, 0.20),
    Spec("squircle", (98, 82, 232, 255), "Invoice Collector", 9, 0.04),
)


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def _rgba(color: tuple[int, int, int, int], alpha: int) -> tuple[int, int, int, int]:
    return (color[0], color[1], color[2], int(_clamp(alpha, 0, 255)))


def _glass_fill(color: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    return (
        (color[0] + 255 * 8) // 9,
        (color[1] + 255 * 8) // 9,
        (color[2] + 255 * 8) // 9,
        14,
    )


def _center(pts: list[list[float]], cx: float, cy: float) -> list[list[float]]:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    mx = 0.5 * (min(xs) + max(xs))
    my = 0.5 * (min(ys) + max(ys))
    return [[p[0] - mx + cx, p[1] - my + cy] for p in pts]


def _tilt(pts: list[list[float]], cx: float, cy: float, ang: float) -> list[list[float]]:
    if abs(ang) < 1e-5:
        return pts
    ct, st = math.cos(ang), math.sin(ang)
    out: list[list[float]] = []
    for x, y in pts:
        dx, dy = x - cx, y - cy
        out.append([cx + ct * dx - st * dy, cy + st * dx + ct * dy])
    return out


def _norm(x: float, y: float) -> tuple[float, float]:
    mag = math.hypot(x, y) or 1.0
    return x / mag, y / mag


def round_polygon(verts: list[list[float]], radius: float, steps: int = 6) -> list[list[float]]:
    n = len(verts)
    out: list[list[float]] = []
    for i in range(n):
        p0 = verts[(i - 1) % n]
        p1 = verts[i]
        p2 = verts[(i + 1) % n]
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
            out.append(
                [
                    u * u * ax + 2.0 * u * t * p1[0] + t * t * bx,
                    u * u * ay + 2.0 * u * t * p1[1] + t * t * by,
                ]
            )
    return out


def regular_poly(cx: float, cy: float, r: float, sides: int, rot: float) -> list[list[float]]:
    return [
        [
            cx + r * math.cos(rot + 2.0 * math.pi * i / sides),
            cy + r * math.sin(rot + 2.0 * math.pi * i / sides),
        ]
        for i in range(sides)
    ]


def circle_points(cx: float, cy: float, r: float, n: int = 64) -> list[list[float]]:
    return [
        [cx + r * math.cos(2.0 * math.pi * i / n), cy + r * math.sin(2.0 * math.pi * i / n)]
        for i in range(n)
    ]


def pebble_points(cx: float, cy: float, rx: float, ry: float, n: int = 64) -> list[list[float]]:
    pts: list[list[float]] = []
    for i in range(n):
        t = 2.0 * math.pi * i / n
        wobble = 1.0 + 0.10 * math.sin(2.0 * t + 0.4) + 0.05 * math.cos(3.0 * t)
        pts.append([cx + rx * wobble * math.cos(t), cy + ry * wobble * math.sin(t)])
    return _center(pts, cx, cy)


def teardrop_points(cx: float, cy: float, s: float, n: int = 72) -> list[list[float]]:
    apex_y = -1.02 * s
    bulb_y = 0.22 * s
    br = 0.70 * s
    dist = bulb_y - apex_y
    alpha = math.asin(_clamp(br / dist, 0.0, 0.99))
    th_l = -math.pi / 2.0 - alpha
    th_r = -math.pi / 2.0 + alpha
    start, end = th_l, th_r - 2.0 * math.pi
    local: list[list[float]] = [[0.0, apex_y]]
    for i in range(n - 1):
        th = start + (end - start) * i / (n - 2)
        local.append([br * math.cos(th), bulb_y + br * math.sin(th)])
    return _center([[cx + x, cy + y] for x, y in local], cx, cy)


def cloud_points(cx: float, cy: float, s: float, n: int = 96) -> list[list[float]]:
    blobs = (
        (-0.50 * s, 0.10 * s, 0.40 * s),
        (0.50 * s, 0.10 * s, 0.40 * s),
        (0.00 * s, -0.42 * s, 0.38 * s),
        (0.00 * s, 0.18 * s, 0.58 * s),
    )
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
    return round_polygon(regular_poly(cx, cy, r * 1.08, 3, -math.pi / 2.0), r * 0.28)


def squircle_points(cx: float, cy: float, r: float, n: int = 64) -> list[list[float]]:
    exp = 2.0 / 5.0
    pts: list[list[float]] = []
    for i in range(n):
        t = 2.0 * math.pi * i / n
        c, s = math.cos(t), math.sin(t)
        pts.append(
            [
                cx + r * math.copysign(abs(c) ** exp, c),
                cy + r * math.copysign(abs(s) ** exp, s),
            ]
        )
    return pts


def shape_points(shape: str, cx: float, cy: float, r: float) -> list[list[float]]:
    if shape == "circle":
        return circle_points(cx, cy, r)
    if shape == "pebble":
        return pebble_points(cx, cy, r * 1.12, r * 0.86)
    if shape == "teardrop":
        return teardrop_points(cx, cy, r)
    if shape == "cloud":
        return cloud_points(cx, cy, r * 1.06)
    if shape == "hex":
        return hex_points(cx, cy, r * 0.98)
    if shape == "triangle":
        return triangle_points(cx, cy, r)
    if shape == "squircle":
        return squircle_points(cx, cy, r * 0.96)
    raise ValueError(shape)


def _tube_half_width(y_rel: float) -> float:
    """Half-width of a cylindrical envelope. y_rel is pixels from chamber center, +down."""
    dome_c = GLASS_TOP + TUBE_RX
    if y_rel <= dome_c:
        dy = y_rel - dome_c
        disc = TUBE_RX * TUBE_RX - dy * dy
        return math.sqrt(max(0.0, disc))
    return TUBE_RX


def envelope_points(cx: float, cy: float, n: int = 72) -> list[list[float]]:
    y_top = cy + GLASS_TOP
    y_bot = cy + GLASS_BOT
    dome_c = y_top + TUBE_RX
    shaft_n = max(8, n // 4)
    dome_n = max(16, n // 2)
    pts: list[list[float]] = []
    for i in range(shaft_n):
        t = i / (shaft_n - 1)
        pts.append([cx - TUBE_RX, y_bot + (dome_c - y_bot) * t])
    for i in range(1, dome_n):
        t = i / dome_n
        a = math.pi + t * math.pi
        pts.append([cx + TUBE_RX * math.cos(a), dome_c + TUBE_RX * math.sin(a)])
    for i in range(shaft_n):
        t = i / (shaft_n - 1)
        pts.append([cx + TUBE_RX, dome_c + (y_bot - dome_c) * t])
    return pts


def scaled_envelope(cx: float, cy: float, scale: float) -> list[list[float]]:
    return [[cx + (x - cx) * scale, cy + (y - cy) * scale] for x, y in envelope_points(cx, cy)]


def highlight_points(cx: float, cy: float, n: int = 18) -> list[list[float]]:
    y0 = GLASS_TOP + TUBE_RX * 0.25
    y1 = GLASS_BOT * 0.62
    ys = [y0 + (y1 - y0) * i / (n - 1) for i in range(n)]
    outer: list[list[float]] = []
    inner: list[list[float]] = []
    for y_rel in ys:
        hw = _tube_half_width(y_rel)
        outer.append([cx - hw * 0.78, cy + y_rel])
        inner.append([cx - hw * 0.50, cy + y_rel + 0.4])
    return outer + list(reversed(inner))


def chamber_limits(body_r: float) -> tuple[float, float, float, float]:
    pad = body_r * 1.32
    xmin = -(TUBE_RX - pad)
    xmax = TUBE_RX - pad
    ymin = GLASS_TOP + pad + 6.0
    ymax = GLASS_BOT - pad
    return xmin, xmax, ymin, ymax


def _disk_sample(rng: random.Random) -> tuple[float, float]:
    ang = rng.uniform(0.0, 2.0 * math.pi)
    mag = math.sqrt(rng.random())
    return mag * math.cos(ang), mag * math.sin(ang) * 0.7


class Gaze:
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


class Floater:
    """Body offset from the chamber center, in pixels."""

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.x = 0.0
        self.y = 0.0
        self.tx = 0.0
        self.ty = 0.0
        self._next = rng.uniform(0.15, 0.9)

    def update(
        self,
        dt: float,
        now: float,
        target: tuple[float, float] | None,
        lim: tuple[float, float, float, float],
    ) -> None:
        xmin, xmax, ymin, ymax = lim
        if target is not None:
            self.tx = _clamp(target[0], xmin, xmax)
            self.ty = _clamp(target[1], ymin, ymax)
        elif now >= self._next:
            if self.rng.random() < 0.38:
                self.tx = self.rng.choice((xmin, xmax)) * self.rng.uniform(0.55, 1.0)
                self.ty = self.rng.uniform(ymin, ymax)
            else:
                self.tx = self.rng.uniform(xmin, xmax)
                self.ty = self.rng.uniform(ymin, ymax)
            self._next = now + self.rng.uniform(0.85, 2.4)
        k = 1.0 - math.exp(-dt * 3.2)
        self.x += (self.tx - self.x) * k
        self.y += (self.ty - self.y) * k


def _capsule(tag: str, cx: float, cy: float, rx: float, ry: float) -> None:
    dpg.configure_item(
        tag,
        pmin=(cx - rx, cy - ry),
        pmax=(cx + rx, cy + ry),
        rounding=min(rx, ry),
    )


def _cell_origin(index: int) -> tuple[float, float]:
    col, row = index % COLS, index // COLS
    return PAD + col * CELL_W, PAD + row * CELL_H


def _chamber_center(index: int) -> tuple[float, float]:
    x0, y0 = _cell_origin(index)
    return x0 + CELL_W * 0.5, y0 + FACE_Y


def _base_top(cy: float) -> float:
    return cy + GLASS_BOT


class Roster:
    def __init__(self) -> None:
        self._gazes = [Gaze(random.Random(spec.seed * 97 + 13)) for spec in FACES]
        self._float = [Floater(random.Random(spec.seed * 53 + 7)) for spec in FACES]
        self._t0 = time.perf_counter()
        self._last = self._t0
        self._build()
        self._paint(0.0)
        dpg.set_frame_callback(dpg.get_frame_count() + 1, self._on_frame)

    def _build(self) -> None:
        for i, spec in enumerate(FACES):
            cx, cy = _chamber_center(i)
            base_top = _base_top(cy)
            flange_h = 6.0
            body_h = 18.0
            base_bot = base_top + flange_h + body_h
            pin_h = 13.0
            pin_w = 3.4
            n_pins = 7
            pin_span = TUBE_RX * 1.55
            shadow_y = base_bot + pin_h + 2.0
            env = envelope_points(cx, cy)
            glass = _glass_fill(spec.color)
            pip_y = cy + GLASS_TOP

            dpg.draw_ellipse(
                (cx - TUBE_RX * 0.95, shadow_y - 5.0),
                (cx + TUBE_RX * 0.95, shadow_y + 7.0),
                color=CLEAR,
                fill=SHADOW,
                tag=f"{i}:shadow",
                parent="face",
            )
            dpg.draw_polygon(
                scaled_envelope(cx, cy, 1.04),
                color=_rgba(spec.color, 36),
                fill=CLEAR,
                thickness=14.0,
                tag=f"{i}:halo",
                parent="face",
            )
            dpg.draw_polygon(
                env,
                color=_rgba(spec.color, 44),
                fill=CLEAR,
                thickness=5.0,
                tag=f"{i}:halo2",
                parent="face",
            )
            dpg.draw_polygon(
                env,
                color=GLASS_EDGE,
                fill=glass,
                thickness=1.7,
                tag=f"{i}:glass",
                parent="face",
            )
            dpg.draw_circle(
                (cx, pip_y - 2.5),
                3.4,
                color=GLASS_EDGE,
                fill=glass,
                tag=f"{i}:pip",
                parent="face",
            )
            dpg.draw_polygon(
                shape_points(spec.shape, cx, cy, FACE_R),
                color=spec.color,
                fill=spec.color,
                thickness=1.0,
                tag=f"{i}:body",
                parent="face",
            )
            dpg.draw_rectangle(
                (0, 0),
                (1, 1),
                color=INK,
                fill=INK,
                rounding=0.5,
                thickness=1.0,
                tag=f"{i}:eye_l",
                parent="face",
            )
            dpg.draw_rectangle(
                (0, 0),
                (1, 1),
                color=INK,
                fill=INK,
                rounding=0.5,
                thickness=1.0,
                tag=f"{i}:eye_r",
                parent="face",
            )
            dpg.draw_polygon(
                highlight_points(cx, cy),
                color=CLEAR,
                fill=HIGHLIGHT,
                thickness=0.0,
                tag=f"{i}:sheen",
                parent="face",
            )
            dpg.draw_ellipse(
                (cx - TUBE_RX * 0.55, pip_y + TUBE_RX * 0.18),
                (cx - TUBE_RX * 0.12, pip_y + TUBE_RX * 0.52),
                color=CLEAR,
                fill=HIGHLIGHT_HARD,
                tag=f"{i}:glint",
                parent="face",
            )
            dpg.draw_ellipse(
                (cx - TUBE_RX * 0.22, pip_y + 2.0),
                (cx + TUBE_RX * 0.22, pip_y + TUBE_RX * 0.22),
                color=CLEAR,
                fill=GLASS_SHEEN,
                tag=f"{i}:crown",
                parent="face",
            )
            fw = TUBE_RX + 8.0
            bw = TUBE_RX + 5.0
            dpg.draw_rectangle(
                (cx - fw, base_top - 1.0),
                (cx + fw, base_top + flange_h),
                color=METAL_DARK,
                fill=METAL_LIP,
                rounding=2.0,
                thickness=1.0,
                tag=f"{i}:flange",
                parent="face",
            )
            dpg.draw_rectangle(
                (cx - bw, base_top + flange_h - 1.0),
                (cx + bw, base_bot),
                color=METAL_DARK,
                fill=METAL,
                rounding=3.0,
                thickness=1.0,
                tag=f"{i}:base",
                parent="face",
            )
            dpg.draw_line(
                (cx - bw + 3.0, base_top + flange_h + 2.0),
                (cx - bw + 3.0, base_bot - 3.0),
                color=METAL_LIGHT,
                thickness=1.4,
                tag=f"{i}:base_shine",
                parent="face",
            )
            for p in range(n_pins):
                px = cx - pin_span * 0.5 + p * pin_span / (n_pins - 1)
                dpg.draw_rectangle(
                    (px - pin_w * 0.5, base_bot - 0.5),
                    (px + pin_w * 0.5, base_bot + pin_h),
                    color=PIN_TIP,
                    fill=PIN,
                    rounding=1.2,
                    thickness=1.0,
                    tag=f"{i}:pin{p}",
                    parent="face",
                )
            tw = max(40.0, len(spec.name) * LABEL_SIZE * 0.55)
            dpg.draw_text(
                (cx - tw * 0.5, shadow_y + 7.0),
                spec.name,
                size=LABEL_SIZE,
                color=LABEL,
                tag=f"{i}:name",
                parent="face",
            )

    def _pointer(self) -> tuple[float, float] | None:
        if not dpg.is_item_hovered("face"):
            return None
        try:
            mx, my = dpg.get_drawing_mouse_pos()
        except Exception:
            return None
        return float(mx), float(my)

    def _on_frame(self) -> None:
        now_abs = time.perf_counter()
        dt = min(0.05, now_abs - self._last)
        self._last = now_abs
        self._paint(now_abs - self._t0, dt)
        if dpg.is_dearpygui_running():
            dpg.set_frame_callback(dpg.get_frame_count() + 1, self._on_frame)

    def _paint(self, now: float, dt: float = 1.0 / 60.0) -> None:
        pointer = self._pointer()
        body_r = FACE_R
        lim = chamber_limits(body_r)
        xmin, xmax, ymin, ymax = lim
        span_x = max(1.0, xmax - xmin)
        for i, spec in enumerate(FACES):
            cx, cy = _chamber_center(i)
            gaze = self._gazes[i]
            floater = self._float[i]
            swim: tuple[float, float] | None = None
            if pointer is not None:
                swim = (pointer[0] - cx, pointer[1] - cy)
            floater.update(dt, now, swim, lim)

            bob = 1.6 * math.sin(now * 2.05 + spec.seed * 0.9)
            fx = cx + floater.x
            fy = cy + floater.y + bob
            follow = None
            if pointer is not None:
                dx = (pointer[0] - fx) / body_r
                dy = (pointer[1] - fy) / body_r
                mag = math.hypot(dx, dy) or 1.0
                if mag > 1.0:
                    dx, dy = dx / mag, dy / mag
                follow = (_clamp(dx, -1.0, 1.0) * 0.70, _clamp(dy, -1.0, 1.0) * 0.58)
            gaze.update(dt, now, follow)

            tilt = (floater.tx - floater.x) / span_x * 0.22 + gaze.x * 0.06
            dpg.configure_item(
                f"{i}:body",
                points=_tilt(shape_points(spec.shape, fx, fy, body_r), fx, fy, tilt),
            )

            pulse = 0.5 + 0.5 * math.sin(now * 2.4 + spec.seed * 0.7)
            dpg.configure_item(f"{i}:halo", color=_rgba(spec.color, int(22 + 20 * pulse)))
            dpg.configure_item(f"{i}:halo2", color=_rgba(spec.color, int(28 + 24 * pulse)))

            openness = 1.0 - gaze.blink
            eye_rx = body_r * 0.10
            eye_ry = body_r * 0.22 * max(0.14, openness)
            spread = body_r * 0.24
            pair_x = gaze.x * body_r * 0.07
            pair_y = gaze.y * body_r * 0.05
            ey = fy + spec.eye_y * body_r + pair_y
            _capsule(f"{i}:eye_l", fx - spread + pair_x, ey, eye_rx, eye_ry)
            _capsule(f"{i}:eye_r", fx + spread + pair_x, ey, eye_rx, eye_ry)


def _self_test() -> int:
    cx, cy, r = 0.0, 0.0, FACE_R
    for spec in FACES:
        pts = shape_points(spec.shape, cx, cy, r)
        assert len(pts) >= 3
        assert all(len(p) == 2 for p in pts)
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        assert min(xs) < cx < max(xs)
        assert min(ys) < cy < max(ys)
        env = envelope_points(cx, cy)
        assert len(env) >= 8
        exs = [p[0] for p in env]
        eys = [p[1] for p in env]
        assert min(exs) < min(xs)
        assert max(exs) > max(xs)
        assert min(eys) < min(ys)
        assert max(eys) > max(ys)
        height = max(eys) - min(eys)
        width = max(exs) - min(exs)
        assert height > width * 1.25
        assert TUBE_RX > FACE_R * 2.0
    xmin, xmax, ymin, ymax = chamber_limits(FACE_R)
    assert xmax - xmin > FACE_R * 1.6
    assert ymax - ymin > FACE_R * 3.5
    sheen = highlight_points(cx, cy)
    assert len(sheen) >= 8
    glow = scaled_envelope(cx, cy, 1.1)
    assert len(glow) == len(envelope_points(cx, cy))
    gaze = Gaze(random.Random(0))
    floater = Floater(random.Random(1))
    lim = chamber_limits(FACE_R)
    for i in range(180):
        gaze.update(1.0 / 60.0, i / 60.0, None)
        floater.update(1.0 / 60.0, i / 60.0, None, lim)
        assert -1.2 <= gaze.x <= 1.2
        assert 0.0 <= gaze.blink <= 1.0
        assert lim[0] - 1.0 <= floater.x <= lim[1] + 1.0
        assert lim[2] - 1.0 <= floater.y <= lim[3] + 1.0
    gaze.update(1.0 / 60.0, 20.0, (0.8, -0.3))
    assert gaze.tx == 0.8 and gaze.ty == -0.3
    floater.update(1.0 / 60.0, 20.0, (80.0, -90.0), lim)
    assert floater.tx == _clamp(80.0, lim[0], lim[1])
    assert floater.ty == _clamp(-90.0, lim[2], lim[3])
    print("ok")
    return 0


def _setup_viewport() -> None:
    dpg.create_context()
    with dpg.theme() as theme:
        with dpg.theme_component(dpg.mvAll):
            dpg.add_theme_style(dpg.mvStyleVar_WindowPadding, 0, 0)
            dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing, 0, 0)
            dpg.add_theme_style(dpg.mvStyleVar_WindowBorderSize, 0)
            dpg.add_theme_style(dpg.mvStyleVar_ScrollbarSize, 0)
            dpg.add_theme_color(dpg.mvThemeCol_WindowBg, BG)
            dpg.add_theme_color(dpg.mvThemeCol_ChildBg, BG)

    with dpg.window(
        tag="root",
        no_title_bar=True,
        no_resize=True,
        no_move=True,
        no_collapse=True,
        no_close=True,
        no_scrollbar=True,
        no_scroll_with_mouse=True,
        width=WIN_W,
        height=WIN_H,
    ):
        dpg.add_drawlist(width=WIN_W, height=WIN_H, tag="face")

    dpg.bind_theme(theme)
    dpg.create_viewport(title="Grokbot", width=WIN_W, height=WIN_H + TITLE_H, resizable=False)
    dpg.set_viewport_vsync(True)
    dpg.setup_dearpygui()
    dpg.set_primary_window("root", True)
    dpg.show_viewport()
    Roster()


def main() -> int:
    if "--self-test" in sys.argv:
        return _self_test()

    _setup_viewport()
    dpg.start_dearpygui()
    dpg.destroy_context()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
