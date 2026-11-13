"""Canvas zoom helpers. Pure math so widget layout can scale uniformly.

World positions stay zoom-independent. The canvas maps them through
``zoom`` + ``pan``, then pixel-snaps edges so repeated wheel notches cannot
drift nodes into each other. The visible grid coarsens (1-2-5 / binary
steps) as you zoom out so cells stay readable.
"""

from __future__ import annotations

import math

ZOOM_MIN = 0.4
ZOOM_MAX = 2.5
ZOOM_FACTOR = 1.1
# On-screen grid at 100% zoom; matches ``mvNodeStyleVar_GridSpacing``.
GRID_BASE = 28.0
_GRID_ZOOM_IN = 2.0
_GRID_ZOOM_OUT = 0.75
_GRID_SPACING_MAX = 224


def clamp_zoom(value: float, lo: float = ZOOM_MIN, hi: float = ZOOM_MAX) -> float:
    return lo if value < lo else hi if value > hi else value


def wheel_steps(wheel_delta: float) -> float:
    """One mouse-wheel notch becomes one zoom step, regardless of OS delta size."""
    if wheel_delta > 0:
        return 1.0
    if wheel_delta < 0:
        return -1.0
    return 0.0


def zoom_after_wheel(current: float, wheel_delta: float, factor: float = ZOOM_FACTOR) -> float:
    return clamp_zoom(current * (factor ** wheel_steps(wheel_delta)))


def scale_point(pos, origin, ratio: float) -> list[float]:
    """Scale a point around origin. Distances between points stay in proportion."""
    return [
        origin[0] + (pos[0] - origin[0]) * ratio,
        origin[1] + (pos[1] - origin[1]) * ratio,
    ]


def scaled_size(base: float, zoom: float, minimum: int = 1) -> int:
    return max(minimum, int(round(base * zoom)))


def floored_size(base: float, zoom: float) -> int:
    """Largest whole pixel that does not exceed ``base * zoom``.

    Vertical widget sizes use this. Rounding each row up compounds through a
    tall node; flooring keeps the natural height at or under the proportional
    one so the canvas can pad it back.
    """
    return max(0, math.floor(float(base) * float(zoom)))


def snap_px(value: float) -> float:
    """Nearest whole pixel. DPG rasterizes on the integer grid."""
    return float(round(value))


def nice_ceiling(value: float) -> float:
    """Smallest 1-2-5 × 10^k that is at least ``value``."""
    if value <= 0:
        return 1.0
    exp = math.floor(math.log10(value))
    frac = value / (10 ** exp)
    if frac <= 1:
        nice = 1
    elif frac <= 2:
        nice = 2
    elif frac <= 5:
        nice = 5
    else:
        nice = 10
    return nice * (10 ** exp)


def unit_step(zoom: float, base: float = 1.0) -> float:
    """World-space snap increment. Coarser as zoom shrinks; always ≥ 1 screen px."""
    return nice_ceiling(base / max(float(zoom), 1e-6))


def snap_to_unit(value: float, zoom: float, base: float = 1.0) -> float:
    step = unit_step(zoom, base)
    return round(value / step) * step


def snap_point_to_unit(pos, zoom: float, base: float = 1.0) -> list[float]:
    return [snap_to_unit(pos[0], zoom, base), snap_to_unit(pos[1], zoom, base)]


def world_to_display(pos, zoom: float, pan=(0.0, 0.0)) -> list[float]:
    """Pixel-snapped editor-grid position from a canonical world point."""
    return [
        snap_px(pos[0] * zoom + pan[0]),
        snap_px(pos[1] * zoom + pan[1]),
    ]


def display_to_world(pos, zoom: float, pan=(0.0, 0.0)) -> list[float]:
    z = float(zoom) if abs(float(zoom)) > 1e-12 else 1.0
    return [(pos[0] - pan[0]) / z, (pos[1] - pan[1]) / z]


def pan_after_zoom(pan, old_zoom: float, new_zoom: float, origin) -> list[float]:
    """Keep the world point under ``origin`` (display space) fixed across a zoom."""
    world = display_to_world(origin, old_zoom, pan)
    return [
        origin[0] - world[0] * new_zoom,
        origin[1] - world[1] * new_zoom,
    ]


def screen_to_grid(mouse, ref_screen, ref_grid) -> list[float]:
    """Map a viewport point into editor-grid space using one laid-out node."""
    return [
        mouse[0] - ref_screen[0] + ref_grid[0],
        mouse[1] - ref_screen[1] + ref_grid[1],
    ]


def scaled_span(origin: float, size: float, zoom: float, pan: float = 0.0, minimum: int = 1) -> int:
    """Pixel-snapped length from snapped edges so neighbors cannot invert."""
    start = snap_px(origin * zoom + pan)
    end = snap_px((origin + size) * zoom + pan)
    return max(minimum, int(end - start))


def grid_spacing(zoom: float, base: float = GRID_BASE) -> int:
    """On-screen DPG grid spacing in pixels. Larger cells when zoomed out."""
    z = max(float(zoom), 1e-6)
    if z >= _GRID_ZOOM_IN:
        return max(1, int(round(base * 0.5)))
    spacing = float(base)
    while z < _GRID_ZOOM_OUT and spacing < _GRID_SPACING_MAX:
        spacing *= 2
        z *= 2
    return max(1, int(round(min(spacing, _GRID_SPACING_MAX))))


def snap_style(value: float, base: float) -> float:
    """Pixel-snap a theme metric. Hairlines stay at least 1px if the base is ≥ 1."""
    snapped = float(round(value))
    if base >= 1.0 and snapped < 1.0:
        return 1.0
    return max(0.0, snapped)


def floor_style(value: float) -> float:
    """Floor a vertical theme metric. A sub-pixel value may be 0.

    Horizontal metrics stay on :func:`snap_style`. A node's width is one
    rounded token, so it does not drift. Vertical padding and spacing do:
    rounding each row up compounds through a tall node.
    """
    return float(max(0, math.floor(float(value))))
