"""Vision board model: colored stickies grouped into named frames.

NOTES and CONTAINERS are the graph parameters. A payload from the old spatial
board (a sticky's ``x``/``y`` and a container rectangle) still loads: a sticky
with no ``frame`` is filed under the last container that covered its center.
That geometry is not written back.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional
from uuid import uuid4

# The old sticky was a 96-unit square placed by its top-left corner.
LEGACY_NOTE_SIZE = 96.0

COLORS = ("teal", "magenta", "amber", "board")

PARAM_NOTES = "NOTES"
PARAM_CONTAINERS = "CONTAINERS"


def new_id() -> str:
    return uuid4().hex[:8]


def normalize_color(value: object) -> str:
    text = str(value or "").strip().lower()
    if text in COLORS:
        return text
    return COLORS[0]


def next_color(name: str) -> str:
    current = normalize_color(name)
    return COLORS[(COLORS.index(current) + 1) % len(COLORS)]


def _clean_id(value: object) -> str:
    text = "".join(ch for ch in str(value or "") if ch.isalnum())
    return text[:16]


def _required_id(value: object) -> str:
    return _clean_id(value) or new_id()


def _as_float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _entries(raw: str) -> list[dict[str, Any]]:
    text = (raw or "").strip()
    if not text:
        return []
    try:
        decoded = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(decoded, list):
        return []
    return [item for item in decoded if isinstance(item, dict)]


@dataclass
class Note:
    """One sticky. ``frame`` is a frame id, or empty when the sticky is loose."""

    id: str = field(default_factory=new_id)
    text: str = ""
    color: str = COLORS[0]
    frame: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "text": self.text,
            "color": normalize_color(self.color),
            "frame": self.frame,
        }


@dataclass
class Frame:
    """A named group of stickies."""

    id: str = field(default_factory=new_id)
    name: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"id": self.id, "name": self.name}


class Board:
    """Stickies and frames in the order they were added."""

    def __init__(
        self,
        notes: Optional[list[Note]] = None,
        frames: Optional[list[Frame]] = None,
    ) -> None:
        self.notes: list[Note] = list(notes or ())
        self.frames: list[Frame] = list(frames or ())

    def note(self, note_id: str) -> Optional[Note]:
        return next((item for item in self.notes if item.id == note_id), None)

    def frame(self, frame_id: str) -> Optional[Frame]:
        return next((item for item in self.frames if item.id == frame_id), None)

    def add_note(self, text: str = "", *, color: str = "", frame: str = "") -> Note:
        known = {item.id for item in self.frames}
        note = Note(
            text=str(text or ""),
            color=normalize_color(color),
            frame=frame if frame in known else "",
        )
        self.notes.append(note)
        return note

    def add_frame(self, name: str = "") -> Frame:
        frame = Frame(name=str(name or ""))
        self.frames.append(frame)
        return frame

    def set_text(self, note_id: str, text: str) -> bool:
        note = self.note(note_id)
        if note is None:
            return False
        note.text = str(text or "")
        return True

    def set_frame_name(self, frame_id: str, name: str) -> bool:
        frame = self.frame(frame_id)
        if frame is None:
            return False
        frame.name = str(name or "")
        return True

    def cycle(self, note_id: str) -> str:
        note = self.note(note_id)
        if note is None:
            return ""
        note.color = next_color(note.color)
        return note.color

    def remove_note(self, note_id: str) -> bool:
        note = self.note(note_id)
        if note is None:
            return False
        self.notes.remove(note)
        return True

    def remove_frame(self, frame_id: str) -> bool:
        frame = self.frame(frame_id)
        if frame is None:
            return False
        self.frames.remove(frame)
        for note in self.notes:
            if note.frame == frame_id:
                note.frame = ""
        return True

    def rows(self) -> list[tuple[str, str]]:
        """Paint order: loose stickies, then each frame followed by its stickies."""
        known = {frame.id for frame in self.frames}
        out: list[tuple[str, str]] = []
        for note in self.notes:
            if note.frame not in known:
                out.append(("note", note.id))
        for frame in self.frames:
            out.append(("frame", frame.id))
            for note in self.notes:
                if note.frame == frame.id:
                    out.append(("note", note.id))
        return out


def _rect_holds(raw: Mapping[str, Any], cx: float, cy: float) -> bool:
    if not all(key in raw for key in ("x", "y", "w", "h")):
        return False
    x = _as_float(raw.get("x"))
    y = _as_float(raw.get("y"))
    w = _as_float(raw.get("w"))
    h = _as_float(raw.get("h"))
    if None in (x, y, w, h):
        return False
    return x <= cx <= x + w and y <= cy <= y + h


def _legacy_frame(
    item: Mapping[str, Any],
    raw_frames: list[dict[str, Any]],
    frames: list[Frame],
) -> str:
    """Frame id for an old sticky, from the container that covered its center."""
    if "x" not in item or "y" not in item:
        return ""
    x = _as_float(item.get("x"))
    y = _as_float(item.get("y"))
    if x is None or y is None:
        return ""
    cx = x + LEGACY_NOTE_SIZE / 2
    cy = y + LEGACY_NOTE_SIZE / 2
    found = ""
    for raw, frame in zip(raw_frames, frames):
        if _rect_holds(raw, cx, cy):
            found = frame.id
    return found


def load_board(parameters: Optional[Mapping[str, str]] = None) -> Board:
    values = parameters or {}
    raw_frames = _entries(values.get(PARAM_CONTAINERS, ""))
    raw_notes = _entries(values.get(PARAM_NOTES, ""))
    frames = [
        Frame(id=_required_id(item.get("id")), name=str(item.get("name") or ""))
        for item in raw_frames
    ]
    notes: list[Note] = []
    for item in raw_notes:
        note = Note(
            id=_required_id(item.get("id")),
            text=str(item.get("text") or ""),
            color=normalize_color(item.get("color")),
            frame=_clean_id(item.get("frame")),
        )
        if "frame" not in item:
            note.frame = _legacy_frame(item, raw_frames, frames)
        notes.append(note)
    return Board(notes=notes, frames=frames)


def dump_board(board: Board) -> dict[str, str]:
    return {
        PARAM_NOTES: json.dumps([note.as_dict() for note in board.notes], ensure_ascii=False),
        PARAM_CONTAINERS: json.dumps(
            [frame.as_dict() for frame in board.frames], ensure_ascii=False
        ),
    }
