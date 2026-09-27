"""Agent — a persistent teammate on the board. Fake runs, real charm.

Prototype scope: every number here is local. There is no harness, no Redis, no
Bench import. A wake starts a run of a couple of seconds, tokens tick up, the
lamp pulses, and the WILDCARD source fires once when the run ends.
"""

from __future__ import annotations

import hashlib
import math
import random
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from megadesk_contracts import layout
from megadesk_contracts.cables import (
    add_wildcard_pin,
    current_graph,
    emit_wildcard,
)
from megadesk_contracts.chrome import (
    MUTED,
    PAPER,
    STATUS_LIVE,
    STATUS_OFF,
    STATUS_WARN,
    mix_rgba,
    scale_rgb,
)
from megadesk_contracts.parameters import coerce_parameters

from agent_faces import (
    COLORS,
    DEFAULT_COLOR,
    DEFAULT_SHAPE,
    FACE_PX,
    FACE_R,
    SHAPES,
    FaceSprite,
    Gaze,
    fmt_tokens,
    follow_vector,
    item_screen_origin,
    mouse_screen,
    normalize_shape,
)

PARAM_AGENT_NAME = "AGENT_NAME"
PARAM_AGENT_LABEL = "AGENT_LABEL"
PARAM_AVATAR_SHAPE = "AVATAR_SHAPE"
PARAM_AVATAR_COLOR = "AVATAR_COLOR"
PARAM_SQUAD_SIZE = "SQUAD_SIZE"

DEFAULT_WIDTH = 200
DEFAULT_HEIGHT = 120

LAMP_PX = 12
LAMP_R = 4.0
EDGE_PAD = 4
FACE_GAP = 6
COLUMN_LIFT = 6
LAMP_GAP = 5
NAME_MAX = 18

STATE_SLEEPING = "sleeping"
STATE_WORKING = "working"
STATE_ATTENTION = "attention"

RUN_MIN_SEC = 1.5
RUN_MAX_SEC = 3.5
TOKENS_PER_SEC_MIN = 300.0
TOKENS_PER_SEC_MAX = 900.0
ATTENTION_ODDS = 5
DEFAULT_LABEL = "SPECIALIST"

# (name, label, shape, color) — the crew a bare drop cycles through.
ROSTER: tuple[tuple[str, str, str, str], ...] = (
    ("Orchestrator", "OFFICER", "wedge", "yellow"),
    ("Lieutenant", "OFFICER", "hex", "red"),
    ("Librarian", "STAFF", "tablet", "cyan"),
    ("Bot Builder", "STAFF", "hex", "cyan"),
    ("Custodian", "SPECIALIST", "squircle", "teal"),
    ("Explorer", "SPECIALIST", "pebble", "violet"),
    ("Account Bot", "SPECIALIST", "circle", "green"),
    ("Brain Bot", "SPECIALIST", "cloud", "pink"),
    ("Class Bot", "SPECIALIST", "pebble", "violet"),
    ("Computer Bot", "SPECIALIST", "hex", "blue"),
    ("Project Bot", "SPECIALIST", "teardrop", "orange"),
    ("Teacher Bot", "SPECIALIST", "circle", "indigo"),
    ("SID Bot", "MACHINE BOT", "tablet", "red"),
    ("CLAM-CICD Bot", "STAFF", "triangle", "green"),
)

_ROSTER_SEQ = 0

_LIVE: dict[str, "AgentNode"] = {}


def next_roster_entry() -> tuple[str, str, str, str]:
    """The next crew member. Consecutive drops build a varied board."""
    global _ROSTER_SEQ
    entry = ROSTER[_ROSTER_SEQ % len(ROSTER)]
    _ROSTER_SEQ += 1
    return entry


def seed_for(text: str) -> int:
    """Stable across processes, unlike ``hash()``."""
    digest = hashlib.blake2s(str(text).encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


def look_from_name(name: str) -> tuple[str, str]:
    """Shape and color for a named agent that brought no avatar parameters."""
    rng = random.Random(seed_for(name))
    shapes = tuple(SHAPES) or (DEFAULT_SHAPE,)
    colors = tuple(COLORS) or (DEFAULT_COLOR,)
    return rng.choice(shapes), rng.choice(colors)


def normalize_color(name: object) -> str:
    text = str(name or "").strip().lower()
    return text if text in tuple(COLORS) else DEFAULT_COLOR


def clip_name(text: str) -> str:
    """Keep a hand-typed name from stretching the card."""
    clean = " ".join(str(text or "").split())
    if len(clean) <= NAME_MAX:
        return clean
    return clean[: NAME_MAX - 1].rstrip() + "\u2026"


def lamp_rgba(state: str, now: float) -> tuple[int, int, int, int]:
    """Lamp color for a state. Pending is blue, attention is orange, idle is muted."""
    if state == STATE_WORKING:
        wave = 0.5 + 0.5 * math.sin(now * 6.0)
        return mix_rgba(scale_rgb(STATUS_LIVE, 0.30), STATUS_LIVE, 0.45 + 0.55 * wave)
    if state == STATE_ATTENTION:
        on = 1.0 if (now % 1.0) < 0.5 else 0.0
        return mix_rgba(scale_rgb(STATUS_WARN, 0.26), STATUS_WARN, on)
    return scale_rgb(STATUS_OFF, 0.55)


class FakeRun:
    """The local lifecycle: sleeping → working → attention or sleeping."""

    def __init__(self, seed: int) -> None:
        self._rng = random.Random(seed)
        self.state = STATE_SLEEPING
        self.tokens = 0.0
        self._left = 0.0
        self._rate = 0.0
        self._busy = False

    @property
    def glow(self) -> float:
        if self.state == STATE_WORKING:
            return 1.0
        if self.state == STATE_ATTENTION:
            return 0.6
        return 0.0

    def wake(self) -> bool:
        """Start a run, or acknowledge attention. True when the state moved."""
        if self._busy:
            return False
        self._busy = True
        try:
            if self.state == STATE_ATTENTION:
                self.state = STATE_SLEEPING
                return True
            if self.state == STATE_WORKING:
                return False
            self.state = STATE_WORKING
            self._left = self._rng.uniform(RUN_MIN_SEC, RUN_MAX_SEC)
            self._rate = self._rng.uniform(TOKENS_PER_SEC_MIN, TOKENS_PER_SEC_MAX)
            return True
        finally:
            self._busy = False

    def advance(self, dt: float) -> bool:
        """Accrue tokens while working. True on the frame a run finishes."""
        if self.state != STATE_WORKING:
            return False
        self.tokens += self._rate * dt
        self._left -= dt
        if self._left > 0.0:
            return False
        self._left = 0.0
        self.state = (
            STATE_ATTENTION
            if self._rng.randrange(ATTENTION_ODDS) == 0
            else STATE_SLEEPING
        )
        return True


class AgentNode:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        values = coerce_parameters(parameters)
        given_name = str(values.get(PARAM_AGENT_NAME, "")).strip()
        if given_name:
            name, label = given_name, DEFAULT_LABEL
            shape, color = look_from_name(given_name)
        else:
            name, label, shape, color = next_roster_entry()
        self._name = clip_name(name)
        self._full_name = " ".join(name.split())
        self._raw_label = str(values.get(PARAM_AGENT_LABEL) or label).strip()
        self._label = self._raw_label.upper()
        self._shape = normalize_shape(values.get(PARAM_AVATAR_SHAPE) or shape)
        self._color = normalize_color(values.get(PARAM_AVATAR_COLOR) or color)

        seed = seed_for(self._full_name)
        self._run = FakeRun(seed)
        self._gaze = Gaze(random.Random(seed ^ 0x5EED))
        self._sprite: FaceSprite | None = None
        self._handlers: int | str | None = None
        self._root_tag = "primary"
        self._clock = 0.0
        self._tokens_text = ""
        self._layout = layout.LayoutScope()

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    # --- build ---

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        self._root_tag = tag_prefix
        _ = width, height

        add_wildcard_pin(
            tag_prefix,
            role="in",
            node="agent",
            on_pulse=self.wake,
            caption="",
        )
        with self._layout, dpg.node_attribute(
            parent=parent, attribute_type=dpg.mvNode_Attr_Static
        ) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            with dpg.group(horizontal=True):
                self._spacer("edge", EDGE_PAD, 0)
                with dpg.group(tag=self._tag("face_hit")):
                    dpg.add_drawlist(
                        width=FACE_PX,
                        height=FACE_PX,
                        tag=self._tag("face"),
                    )
                self._layout.record(self._tag("face"), FACE_PX, FACE_PX)
                self._spacer("face_gap", FACE_GAP, 0)
                with dpg.group():
                    self._spacer("column_lift", 0, COLUMN_LIFT)
                    dpg.add_text(self._name, tag=self._tag("name"), color=PAPER)
                    dpg.add_text(self._label, tag=self._tag("label"), color=MUTED)
                    self._spacer("stack", 0, 2)
                    with dpg.group(horizontal=True):
                        with dpg.group(tag=self._tag("lamp_hit")):
                            with dpg.drawlist(
                                width=LAMP_PX,
                                height=LAMP_PX,
                                tag=self._tag("lamp"),
                            ):
                                dpg.draw_circle(
                                    (LAMP_PX * 0.5, LAMP_PX * 0.5),
                                    LAMP_R,
                                    fill=lamp_rgba(self._run.state, 0.0),
                                    color=lamp_rgba(self._run.state, 0.0),
                                    tag=self._tag("lamp_dot"),
                                )
                        self._layout.record(self._tag("lamp"), LAMP_PX, LAMP_PX)
                        self._spacer("lamp_gap", LAMP_GAP, 0)
                        dpg.add_text(
                            fmt_tokens(0),
                            tag=self._tag("tokens"),
                            color=MUTED,
                        )
        add_wildcard_pin(tag_prefix, role="out", node="agent", caption="")

        self._sprite = FaceSprite(
            self._tag("face"),
            self._tag("sprite"),
            shape=self._shape,
            color=self._color,
            seed=seed_for(self._full_name),
        )
        self._sprite.build()

        self._bind_face_click()
        # A drawlist only accepts draw items as children, so the tooltip hangs on
        # the group wrapping it.
        self._tooltip(self._tag("face_hit"), "click to wake")
        self._tooltip(
            self._tag("lamp_hit"),
            self._run.state,
            tip_tag=self._tag("lamp_tip"),
        )
        self._tooltip(self._tag("tokens"), "tokens spent this session")
        if self._name != self._full_name:
            self._tooltip(self._tag("name"), self._full_name)

        self._tokens_text = fmt_tokens(0)
        dpg.set_item_user_data(parent, self.attach())
        _LIVE[tag_prefix] = self
        self.evaluate(0.0)

    def _bind_face_click(self) -> None:
        with dpg.item_handler_registry(tag=self._tag("face_handlers")) as registry:
            dpg.add_item_clicked_handler(callback=self._on_face_clicked)
        self._handlers = registry
        dpg.bind_item_handler_registry(self._tag("face"), registry)

    def _tooltip(self, tag: str, text: str, *, tip_tag: str | None = None) -> None:
        with dpg.tooltip(tag):
            if tip_tag is None:
                dpg.add_text(text, color=MUTED)
            else:
                dpg.add_text(text, color=MUTED, tag=tip_tag)

    def _spacer(self, suffix: str, width: float, height: float) -> None:
        tag = self._tag(suffix)
        dpg.add_spacer(width=int(width), height=int(height), tag=tag)
        self._layout.record(tag, width, height)

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def _apply_zoom(self, zoom: float) -> None:
        self._layout.apply_zoom(zoom)
        bus = current_graph()
        now = float(getattr(bus, "clock", self._clock) or self._clock)
        self._paint_lamp(now, zoom)
        self._paint_face(0.0, now, zoom)

    def attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            bus.attach(
                key,
                evaluate=self.evaluate,
                apply_zoom=self._apply_zoom,
                zoomable=self.zoomable_items(),
            )
            bind = getattr(bus, "bind_wildcard", None)
            if callable(bind):
                bind(f"{key}::wildcard.in", self.wake)

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    # --- frame ---

    def evaluate(self, dt: float) -> None:
        self._clock += dt
        bus = current_graph()
        now = float(getattr(bus, "clock", self._clock) or self._clock)
        zoom = float(getattr(bus, "zoom", 1.0) or 1.0)

        was = self._run.state
        finished = self._run.advance(dt)
        if self._run.state != was:
            self._sync_state_text()
        if finished:
            emit_wildcard(self._root_tag)

        self._paint_tokens()
        self._paint_lamp(now, zoom)
        self._paint_face(dt, now, zoom)

    def _paint_tokens(self) -> None:
        text = fmt_tokens(int(self._run.tokens))
        if text == self._tokens_text:
            return
        self._tokens_text = text
        tag = self._tag("tokens")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, text)

    def _paint_lamp(self, now: float, zoom: float) -> None:
        tag = self._tag("lamp_dot")
        if not dpg.does_item_exist(tag):
            return
        rgba = lamp_rgba(self._run.state, now)
        half = LAMP_PX * 0.5 * zoom
        dpg.configure_item(
            tag,
            center=(half, half),
            radius=LAMP_R * zoom,
            fill=rgba,
            color=rgba,
        )

    def _paint_face(self, dt: float, now: float, zoom: float) -> None:
        if self._sprite is None:
            return
        half = FACE_PX * 0.5 * zoom
        radius = FACE_R * zoom
        self._gaze.update(dt, now, self._follow(half, radius))
        self._sprite.paint(
            half,
            half,
            radius,
            gaze=self._gaze,
            glow=self._run.glow,
            now=now,
        )

    def _follow(self, half: float, radius: float):
        origin = item_screen_origin(self._tag("face"))
        if origin is None:
            return None
        mouse = mouse_screen()
        if mouse is None:
            return None
        center = (origin[0] + half, origin[1] + half)
        return follow_vector(center, mouse, radius)

    def _sync_state_text(self) -> None:
        tag = self._tag("lamp_tip")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, self._run.state)

    # --- actions ---

    def wake(self) -> None:
        """Start a fake run, or acknowledge attention."""
        if self._run.wake():
            self._sync_state_text()

    def _on_face_clicked(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.wake()

    def status(self) -> dict:
        return {
            "state": self._run.state,
            "tokens": int(self._run.tokens),
            "name": self._full_name,
            "label": self._label,
            "shape": self._shape,
            "color": self._color,
        }

    def parameters(self) -> dict[str, str]:
        return {
            PARAM_AGENT_NAME: self._full_name,
            PARAM_AGENT_LABEL: self._raw_label,
            PARAM_AVATAR_SHAPE: self._shape,
            PARAM_AVATAR_COLOR: self._color,
        }

    def shutdown(self) -> None:
        if self._sprite is not None:
            self._sprite.destroy()
            self._sprite = None
        if self._handlers is not None:
            if dpg.does_item_exist(self._handlers):
                dpg.delete_item(self._handlers)
            self._handlers = None
        _LIVE.pop(self._root_tag, None)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    AgentNode(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def wake(tag_prefix: str) -> None:
    """WAKE. Start a fake run on this agent, or acknowledge attention."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return
    node.wake()


def status(tag_prefix: str) -> dict:
    """STATUS. State, tokens, and look of this agent. Empty when not hosted."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    return node.status()


def read_parameters(tag_prefix: str) -> dict[str, str]:
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    return node.parameters()
