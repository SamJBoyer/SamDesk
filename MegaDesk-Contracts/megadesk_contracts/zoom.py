"""Canvas zoom helpers. Pure math so widget layout can scale uniformly."""

ZOOM_MIN = 0.4
ZOOM_MAX = 2.5
ZOOM_FACTOR = 1.1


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
