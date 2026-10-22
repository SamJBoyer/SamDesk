"""AETHER-derived visual tokens for SamDesk canvas and hosted FEs.

Source of feel: SamDesk-Canvas/docs/STYLE.md (ported from Aether). Nodes import
this module instead of inventing a fourth palette.
"""

from __future__ import annotations

import colorsys
import time
from dataclasses import dataclass

INK = (10, 12, 18, 255)
GRID_BG = (8, 9, 14, 255)
NODE_BG = (16, 18, 26, 255)
CHROME = (8, 10, 16, 255)
FRAME = (22, 26, 36, 255)
BUTTON = (28, 34, 48, 255)
POPUP = (14, 16, 24, 250)

PAPER = (228, 232, 240, 255)
MUTED = (140, 150, 168, 255)
HINT = (90, 98, 114, 255)
HAIRLINE = (36, 42, 58, 255)
GRID_LINE = (26, 30, 42, 255)
GRID_PRIMARY = (42, 50, 70, 255)

SIGNAL = (64, 220, 255, 255)
COLOR = (232, 92, 196, 255)
GATE = (255, 186, 72, 255)
# WORK is the addressing accent: purple, so a WORK cable is not a cyan SIGNAL link.
# Git reuses SIGNAL. WILDCARD and POLL reuse GATE; they are triggers, not new accents.
WORK = (176, 96, 255, 255)
WILDCARD = GATE

# Semantic status. The only mapping for success, failure, pending, and
# warning. Cable accents (SIGNAL, COLOR, GATE, WORK) stay on pins and links.
# Same night-studio family: moderate saturation, high value, hues parked so
# they stay readable on ink navy. Do not restate these RGB values elsewhere.
CHERRY = (248, 92, 112, 255)  # #F85C70 failure — red
GREEN = (72, 220, 148, 255)  # #48DC94 success — green
BLUE = (72, 148, 250, 255)  # #4894FA pending — blue
ORANGE = (255, 138, 46, 255)  # #FF8A2E warning — orange

NODE_HOVER = (20, 22, 32, 255)
# Idle body is NODE_BG. Selected lifts toward SIGNAL so a multi-select reads
# at a glance, without turning the body into a cable accent.
NODE_SELECTED = (25, 54, 67, 255)

STATUS_SUCCESS = GREEN
STATUS_FAILURE = CHERRY
STATUS_PENDING = BLUE
STATUS_WARNING = ORANGE

# Older names for the same four colors.
STATUS_OK = STATUS_SUCCESS
STATUS_FAIL = STATUS_FAILURE
STATUS_LIVE = STATUS_PENDING
STATUS_WARN = STATUS_WARNING
STATUS_OFF = MUTED

STATUS_COLORS = {
    "success": STATUS_SUCCESS,
    "failure": STATUS_FAILURE,
    "pending": STATUS_PENDING,
    "warning": STATUS_WARNING,
}

# Lamps that report a pingable remote (GitHub, a cloud computer, the same
# kind of service). Error is red, connected is green, connecting pulses blue.
# Idle — no target yet — stays muted. Do not invent a second pulse.
CONN_ERROR = "error"
CONN_CONNECTED = "connected"
CONN_CONNECTING = "connecting"
CONN_IDLE = "idle"
CONN_PULSE_SEC = 1.1
CONN_LAMP_TIP = "red: unreachable · green: connected · pulsing blue: connecting"


def connection_lamp_color(
    state: str, now: float | None = None
) -> tuple[int, int, int, int]:
    """RGBA for a remote-connection lamp.

    ``error`` is red, ``connected`` is green, ``connecting`` breathes between
    muted and blue. Any other state, including ``idle``, is muted.
    """
    if state == CONN_ERROR:
        return STATUS_FAILURE
    if state == CONN_CONNECTED:
        return STATUS_SUCCESS
    if state == CONN_CONNECTING:
        clock = time.monotonic() if now is None else float(now)
        phase = (clock / CONN_PULSE_SEC) % 1.0
        level = 0.35 + 0.65 * abs(1.0 - 2.0 * phase)
        return mix_rgba(STATUS_OFF, STATUS_PENDING, level)
    return STATUS_OFF


def clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if value < lo else hi if value > hi else value


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def mix_rgba(a, b, t: float):
    t = clamp(t)
    return (
        int(lerp(a[0], b[0], t)),
        int(lerp(a[1], b[1], t)),
        int(lerp(a[2], b[2], t)),
        int(lerp(a[3] if len(a) > 3 else 255, b[3] if len(b) > 3 else 255, t)),
    )


def scale_rgb(color, amount: float, alpha: int | None = None):
    return (
        int(clamp(color[0] * amount, 0, 255)),
        int(clamp(color[1] * amount, 0, 255)),
        int(clamp(color[2] * amount, 0, 255)),
        color[3] if alpha is None else alpha,
    )


def as_rgb(color) -> tuple[int, int, int]:
    if len(color) >= 3 and color[0] <= 1.0 and color[1] <= 1.0 and color[2] <= 1.0:
        return (int(color[0] * 255), int(color[1] * 255), int(color[2] * 255))
    return (int(color[0]), int(color[1]), int(color[2]))


def shift_hue(rgb, degrees: float, saturation: float = 1.0, value: float = 1.0):
    r, g, b = [c / 255.0 for c in rgb[:3]]
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    h = (h + degrees / 360.0) % 1.0
    s = clamp(s * saturation)
    v = clamp(v * value)
    nr, ng, nb = colorsys.hsv_to_rgb(h, s, v)
    return (int(nr * 255), int(ng * 255), int(nb * 255), 255)


@dataclass(frozen=True)
class NodeCostume:
    """Identity on the title bar — costume, not a new cable language."""

    title: str
    caption: str
    title_color: tuple[int, int, int, int]
    hover_color: tuple[int, int, int, int]


# Dark / bright pairs in one hue. Full SIGNAL/COLOR/GATE/WORK stay off title bars.
_COSTUMES: dict[str, NodeCostume] = {
    "work_dispatcher": NodeCostume(
        "  WORKDISPATCHER",
        "01   gate",
        (18, 92, 110, 255),
        (28, 130, 150, 255),
    ),
    "cloud_factory": NodeCostume(
        "  CLOUDFACTORY",
        "02   factory",
        (36, 48, 118, 255),
        (72, 92, 190, 255),
    ),
    "cloud_remote": NodeCostume(
        "  CLOUDREMOTE",
        "09   machine",
        (24, 72, 88, 255),
        (40, 118, 140, 255),
    ),
    "auto_integrate": NodeCostume(
        "  MERGEMANAGER",
        "03   merge",
        (110, 72, 28, 255),
        (168, 118, 48, 255),
    ),
    "pr_manager": NodeCostume(
        "  PRMANAGER",
        "04   review",
        (112, 36, 92, 255),
        (168, 58, 132, 255),
    ),
    "git": NodeCostume(
        "  GIT",
        "05   remote",
        (20, 96, 74, 255),
        (34, 150, 116, 255),
    ),
    "folder": NodeCostume(
        "  FOLDER",
        "11   local",
        (58, 60, 34, 255),
        (96, 100, 58, 255),
    ),
    "git_issue_builder": NodeCostume(
        "  ISSUEBUILDER",
        "10   issue",
        (32, 84, 140, 255),
        (52, 130, 204, 255),
    ),
    "pulse": NodeCostume(
        "  PULSE",
        "06   timer",
        (18, 92, 110, 255),
        (28, 130, 150, 255),
    ),
    "agent": NodeCostume("  AGENT", "07   agent", (58, 40, 110, 255), (96, 70, 170, 255)),
    "squad": NodeCostume("  SQUAD", "08   squad", (44, 34, 96, 255), (80, 62, 150, 255)),
    "oscillator": NodeCostume(
        "  OSCILLATOR",
        "01   source",
        (18, 92, 110, 255),
        (28, 130, 150, 255),
    ),
    "chroma": NodeCostume(
        "  CHROMA",
        "02   alchemy",
        (112, 36, 92, 255),
        (168, 58, 132, 255),
    ),
    "stage": NodeCostume(
        "  STAGE",
        "03   cinema",
        (36, 48, 118, 255),
        (72, 92, 190, 255),
    ),
}

_DEFAULT_COSTUME = NodeCostume(
    "  NODE",
    "node",
    (40, 48, 64, 255),
    (70, 86, 110, 255),
)


def selected_title_color(hover):
    """Title bar once the node is selected: the costume hue, pulled toward paper."""
    return mix_rgba(hover, (255, 255, 255, 255), 0.5)


def costume_for(name: str) -> NodeCostume:
    known = _COSTUMES.get(name)
    if known is not None:
        return known
    slug = "".join(ch for ch in (name or "") if ch.isalnum())
    title = f"  {slug.upper()}" if slug else _DEFAULT_COSTUME.title
    return NodeCostume(
        title,
        "node",
        _DEFAULT_COSTUME.title_color,
        _DEFAULT_COSTUME.hover_color,
    )
