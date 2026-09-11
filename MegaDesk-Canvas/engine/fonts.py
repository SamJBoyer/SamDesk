"""Resolve a UI typeface on Windows and Linux without baking in one OS path."""

from __future__ import annotations

import os
from pathlib import Path

_REGULAR_FALLBACKS = (
    Path(r"C:\Windows\Fonts\segoeui.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
    Path("/usr/share/fonts/truetype/freefont/FreeSans.ttf"),
)

_BOLD_FALLBACKS = (
    Path(r"C:\Windows\Fonts\segoeuib.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"),
)


def font_candidates(kind: str = "regular") -> list[Path]:
    env_key = "MEGADESK_FONT_BOLD" if kind == "bold" else "MEGADESK_FONT"
    fallbacks = _BOLD_FALLBACKS if kind == "bold" else _REGULAR_FALLBACKS
    paths: list[Path] = []
    override = os.environ.get(env_key)
    if override:
        paths.append(Path(override))
    paths.extend(fallbacks)
    return paths


def first_font_file(candidates: list[Path] | None = None) -> str | None:
    for path in candidates or font_candidates("regular"):
        try:
            if path.is_file():
                return str(path)
        except OSError:
            continue
    return None


def resolve_ui_fonts() -> tuple[str | None, str | None]:
    regular = first_font_file(font_candidates("regular"))
    bold = first_font_file(font_candidates("bold"))
    if bold is None:
        bold = regular
    return regular, bold
