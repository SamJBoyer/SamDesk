"""Pick a font size so wrapped text stays inside a box.

Pure: the caller measures. Dear PyGui is not imported here, so a graph runner
can load the model without it.
"""

from __future__ import annotations

from typing import Callable

Measure = Callable[[str, int, float], tuple[float, float]]


def choose_font_size(
    text: str,
    inner_w: float,
    inner_h: float,
    base: int,
    measure: Measure,
) -> int:
    """Largest size from ``base`` down to 1 whose text fits ``inner_w`` by ``inner_h``.

    Empty text keeps ``base``. ``measure(text, size, inner_w)`` returns the
    wrapped width and height at that size. A size fits when both are within
    half a pixel of the box. When nothing fits, the size is 1.
    """
    start = max(1, int(base))
    if not text:
        return start
    if inner_w < 1 or inner_h < 1:
        return 1
    for size in range(start, 0, -1):
        width, height = measure(text, size, inner_w)
        if width <= inner_w + 0.51 and height <= inner_h + 0.51:
            return size
    return 1
