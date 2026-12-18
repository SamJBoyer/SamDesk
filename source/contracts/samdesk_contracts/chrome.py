"""AETHER-derived visual tokens for SamDesk canvas and hosted FEs.

Source of feel: docs/policies/node-style.md (ported from Aether). Nodes import
this module instead of inventing a fourth palette.
"""

from __future__ import annotations

import colorsys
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
# Git reuses SIGNAL. WHEN reuses GATE; it is a trigger, not a new accent.
# WORK_ORDER and TASK are addressing cables and use WORK.
WORK = (176, 96, 255, 255)
# Value cables for the three strings a work order names. Each is its own
# accent, so a repo thread is not a gh thread and a command is not a target.
REPO = (48, 196, 176, 255)  # #30C4B0 mint — a repository URL
TARGET = (196, 214, 72, 255)  # #C4D648 lime — a branch or a git issue
COMMAND = (132, 156, 255, 255)  # #849CFF periwinkle — the prompt and context

# Semantic status. The only mapping for success, failure, pending, and
# warning. Cable accents (SIGNAL, COLOR, GATE, WORK, REPO, TARGET, COMMAND)
# stay on pins and links.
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

# Sticky paper. The note face is this yellow; the ink is dark so type reads on it.
STICKY = (253, 226, 124, 255)
STICKY_EDGE = (212, 178, 58, 255)
STICKY_INK = (46, 42, 30, 255)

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

# A lamp for the link between SamDesk and a remote. Three colors, one meaning:
# green connected, pulsing blue connecting, red error. No url and no cable are
# red, the same as any other failure. The dot is always visible.
CONNECTION_LAMP_TIP = "green: connected · blue: connecting · red: error"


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


def connecting_lamp(now: float, period: float = 1.1):
    """Pulsing blue while a remote connection is still opening.

    Brightness moves. The hue stays blue, so the lamp does not fade to grey
    or to a second status color.
    """
    phase = (float(now) / period) % 1.0
    tri = 1.0 - abs(2.0 * phase - 1.0)
    return scale_rgb(BLUE, 0.35 + 0.65 * tri)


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


# Class hues. Two nodes in a class share the pair so the header, outline, and
# catalog icon read as one color. Titles are the clear mid-tones of the
# instrument headers, bright enough that paper text still sits on them.
# Hover is the bright half: a purple or orange ring, or a blue or red icon
# fill. Orange is the amber header. Blue is the steel-blue header.
# Full cable accents stay off title bars.
_PURPLE_TITLE = (112, 46, 164, 255)
_PURPLE_HOVER = (148, 70, 214, 255)
_ORANGE_TITLE = (110, 72, 28, 255)
_ORANGE_HOVER = (168, 118, 48, 255)
_BLUE_TITLE = (32, 84, 140, 255)
_BLUE_HOVER = (52, 130, 204, 255)
_RED_TITLE = (156, 44, 54, 255)
_RED_HOVER = (208, 68, 80, 255)
# Claude Code Factory: rose. Distinct from the purple Cursor factories, the red Pulse,
# and every other class hue.
_ROSE_TITLE = (150, 36, 108, 255)
_ROSE_HOVER = (220, 78, 168, 255)
# Command sources. The STAGE indigo pair: a dark cousin of COMMAND, not the cable.
_INDIGO_TITLE = (36, 48, 118, 255)
_INDIGO_HOVER = (72, 92, 190, 255)
# Notes. Dark gold, so the light title still reads, and the same pair as Vision Board.
_NOTE_TITLE = (92, 68, 24, 255)
_NOTE_HOVER = (214, 168, 64, 255)

_COSTUMES: dict[str, NodeCostume] = {
    "IssueSelector": NodeCostume(
        "  ISSUE SELECTOR",
        "01   gate",
        _ORANGE_TITLE,
        _ORANGE_HOVER,
    ),
    "CursorCloudFactory": NodeCostume(
        "  CURSOR CLOUD FACTORY",
        "02   factory",
        _PURPLE_TITLE,
        _PURPLE_HOVER,
    ),
    "CursorRemoteFactory": NodeCostume(
        "  CURSOR REMOTE FACTORY",
        "09   machine",
        _PURPLE_TITLE,
        _PURPLE_HOVER,
    ),
    "ClaudeCodeFactory": NodeCostume(
        "  CLAUDE CODE FACTORY",
        "21   code",
        _ROSE_TITLE,
        _ROSE_HOVER,
    ),
    "MergeResolver": NodeCostume(
        "  MERGE RESOLVER",
        "03   merge",
        _ORANGE_TITLE,
        _ORANGE_HOVER,
    ),
    "BranchSelector": NodeCostume(
        "  BRANCH SELECTOR",
        "15   branch",
        _ORANGE_TITLE,
        _ORANGE_HOVER,
    ),
    "GhAccessNode": NodeCostume(
        "  GH ACCESS NODE",
        "05   remote",
        _BLUE_TITLE,
        _BLUE_HOVER,
    ),
    "CursorSkill": NodeCostume(
        "  CURSOR SKILL",
        "17   skill",
        _BLUE_TITLE,
        _BLUE_HOVER,
    ),
    "Folder": NodeCostume(
        "  FOLDER",
        "11   local",
        (58, 60, 34, 255),
        (96, 100, 58, 255),
    ),
    "FreehandCommand": NodeCostume(
        "  FREEHAND COMMAND",
        "17   command",
        _INDIGO_TITLE,
        _INDIGO_HOVER,
    ),
    "IssueBuilder": NodeCostume(
        "  ISSUEBUILDER",
        "10   issue",
        _BLUE_TITLE,
        _BLUE_HOVER,
    ),
    "Pulse": NodeCostume(
        "  PULSE",
        "06   timer",
        _RED_TITLE,
        _RED_HOVER,
    ),
    "Model": NodeCostume(
        "  MODEL",
        "07   who",
        _BLUE_TITLE,
        _BLUE_HOVER,
    ),
    "TaskStage": NodeCostume(
        "  TASK STAGE",
        "08   stage",
        _ORANGE_TITLE,
        _ORANGE_HOVER,
    ),
    # Work order output. Same orange as the dispatchers. Not the WORK cable.
    "WorkOrderStage": NodeCostume(
        "  WORK STAGE",
        "18   order",
        _ORANGE_TITLE,
        _ORANGE_HOVER,
    ),
    "Switch": NodeCostume(
        "  SWITCH",
        "12   switch",
        _ORANGE_TITLE,
        _ORANGE_HOVER,
    ),
    "Webhook": NodeCostume(
        "  WEBHOOK",
        "13   json",
        _BLUE_TITLE,
        _BLUE_HOVER,
    ),
    "PRNumber": NodeCostume(
        "  PRNUMBER",
        "14   number",
        _BLUE_TITLE,
        _BLUE_HOVER,
    ),
    "VisionBoard": NodeCostume(
        "  VISIONBOARD",
        "07   board",
        _NOTE_TITLE,
        _NOTE_HOVER,
    ),
    "StickyNote": NodeCostume(
        "  STICKY NOTE",
        "19   note",
        _NOTE_TITLE,
        _NOTE_HOVER,
    ),
    # Harness demo for the cable multiplexer. Not a catalog node. Blue, with
    # the git and webhook headers — a switch, not a new accent.
    "CableMux": NodeCostume(
        "  CABLE MUX",
        "16   mux",
        _BLUE_TITLE,
        _BLUE_HOVER,
    ),
}

_DEFAULT_COSTUME = NodeCostume(
    "  NODE",
    "node",
    (40, 48, 64, 255),
    (70, 86, 110, 255),
)

# Catalog ids from before the display-name rename. Graphs and callers that
# still say the old name resolve to the camel-case name on the title bar.
_NODE_ALIASES = {
    # IssueSelector was TicketDispatcher. Saved graphs keep that name, and
    # the catalog id work_dispatcher.
    "work_dispatcher": "IssueSelector",
    "TicketDispatcher": "IssueSelector",
    "cloud_factory": "CursorCloudFactory",
    "cloud_remote": "CursorRemoteFactory",
    "merge_manager": "MergeResolver",
    "git": "GhAccessNode",
    "folder": "Folder",
    "git_issue_builder": "IssueBuilder",
    "pulse": "Pulse",
    "model": "Model",
    # WorkStage was this node. Saved graphs keep that name, and the catalog
    # id work_stage. Wave 2's new stage is WorkOrderStage, so WorkStage can
    # keep meaning TaskStage.
    "work_stage": "TaskStage",
    "WorkStage": "TaskStage",
    # TestDispatcher sent a local skill at an open pull. That job is now
    # Branch Selector (TARGET) plus a command node. Saved graphs keep the name.
    "TestDispatcher": "BranchSelector",
    "switch": "Switch",
    "git_webhook": "Webhook",
    "pull_number": "PRNumber",
    "vision_board": "VisionBoard",
}


def canonical_node_name(name: str) -> str:
    """Camel-case catalog name. An old id maps forward; a current name stays."""
    text = str(name or "").strip()
    return _NODE_ALIASES.get(text, text)


def selected_title_color(hover):
    """Title bar once the node is selected: the costume hue, pulled toward paper."""
    return mix_rgba(hover, (255, 255, 255, 255), 0.5)


def costume_for(name: str) -> NodeCostume:
    name = canonical_node_name(name)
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
