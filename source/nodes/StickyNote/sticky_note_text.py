"""Word wrap and font fitting for the sticky face (no Dear PyGui)."""

from __future__ import annotations

NOTE_PAD = 10.0
CHAR_ASPECT = 0.5
LINE_SPACING = 1.15
FONT_MAX = 20.0
FONT_MIN = 8.0


def wrap_lines(text: str, max_chars: int) -> list[str]:
    if max_chars < 1:
        max_chars = 1
    lines: list[str] = []
    for paragraph in text.split("\n"):
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        current = ""
        for word in words:
            while len(word) > max_chars:
                if current:
                    lines.append(current)
                    current = ""
                lines.append(word[:max_chars])
                word = word[max_chars:]
            if not current:
                current = word
            elif len(current) + 1 + len(word) <= max_chars:
                current = f"{current} {word}"
            else:
                lines.append(current)
                current = word
        lines.append(current)
    return lines


def fit_text(
    text: str,
    box_w: float,
    box_h: float,
    *,
    pad: float = NOTE_PAD,
) -> tuple[float, list[str]]:
    inner_w = max(1.0, box_w - 2 * pad)
    inner_h = max(1.0, box_h - 2 * pad)
    if not text.strip():
        return FONT_MAX, []

    size = FONT_MAX
    lines: list[str] = []
    while size >= FONT_MIN:
        lines = wrap_lines(text, int(inner_w / (size * CHAR_ASPECT)))
        if len(lines) * size * LINE_SPACING <= inner_h:
            return size, lines
        size -= 1.0

    size = FONT_MIN
    lines = wrap_lines(text, int(inner_w / (size * CHAR_ASPECT)))
    room = max(1, int(inner_h / (size * LINE_SPACING)))
    return size, lines[:room]