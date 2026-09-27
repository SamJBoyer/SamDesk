"""Fill the X display. Xvfb has no window manager, so maximize is a no-op."""

from __future__ import annotations

import os
import re
import subprocess

DEFAULT_WINDOW = (1280, 800)
SCREEN_ENV = "MEGADESK_SCREEN"
FILL_ENV = "MEGADESK_FILL_DISPLAY"
DECORATED_ENV = "MEGADESK_VIEWPORT_DECORATED"

_DIMENSIONS = re.compile(r"dimensions:\s+(\d+)x(\d+)\s+pixels")


def parse_screen_spec(spec: str) -> tuple[int, int]:
    parts = spec.strip().lower().replace(" ", "").split("x")
    if len(parts) < 2:
        raise ValueError(f"expected WxH, got {spec!r}")
    width, height = int(parts[0]), int(parts[1])
    if width < 1 or height < 1:
        raise ValueError(f"expected positive size, got {spec!r}")
    return width, height


def parse_xdpyinfo(text: str) -> tuple[int, int] | None:
    match = _DIMENSIONS.search(text)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def read_display_size(display: str | None = None) -> tuple[int, int] | None:
    env = os.environ.copy()
    if display:
        env["DISPLAY"] = display
    try:
        result = subprocess.run(
            ["xdpyinfo"],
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
    return parse_xdpyinfo(result.stdout)


def _env_int(name: str) -> int | None:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 1 else None


def env_screen_size() -> tuple[int, int] | None:
    spec = (os.environ.get(SCREEN_ENV) or "").strip()
    if spec:
        try:
            return parse_screen_spec(spec)
        except ValueError:
            pass
    width = _env_int("MEGADESK_VIEWPORT_WIDTH") or _env_int("SCREEN_WIDTH")
    height = _env_int("MEGADESK_VIEWPORT_HEIGHT") or _env_int("SCREEN_HEIGHT")
    if width and height:
        return width, height
    return None


def viewport_size() -> tuple[int, int]:
    return read_display_size() or env_screen_size() or DEFAULT_WINDOW


def _flag(name: str) -> str:
    return (os.environ.get(name) or "").strip().lower()


def should_fill_display() -> bool:
    flag = _flag(FILL_ENV)
    if flag in {"1", "true", "yes", "on"}:
        return True
    if flag in {"0", "false", "no", "off"}:
        return False
    decorated = _flag(DECORATED_ENV)
    if decorated in {"0", "false", "no", "off"}:
        return True
    return read_display_size() is not None


def viewport_decorated() -> bool:
    """OS window chrome. Selkies / Xvfb sets MEGADESK_VIEWPORT_DECORATED=0."""
    return _flag(DECORATED_ENV) not in {"0", "false", "no", "off"}


# Menu + HUD above the editor, status strip below. Matches Aether fill math.
TOP_CHROME = 80
BOTTOM_CHROME = 40


def editor_host_height(
    viewport_height: int, top: int = TOP_CHROME, bottom: int = BOTTOM_CHROME
) -> int:
    return max(120, int(viewport_height) - top - bottom)
