"""Squad — a crew folded into one node. One lifecycle, a huddle of faces.

Prototype scope matches Agent: nothing here talks to a backend. Descend into a
squad's own graph is not implemented; a second graph file fakes the breadcrumb.
"""

from __future__ import annotations

import random
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from megadesk_contracts import layout
from megadesk_contracts.cables import (
    add_wildcard_pin,
    current_graph,
    emit_wildcard,
)
from megadesk_contracts.chrome import MUTED, PAPER
from megadesk_contracts.parameters import coerce_parameters

from agent_app import (
    COLUMN_LIFT,
    EDGE_PAD,
    FACE_GAP,
    LAMP_GAP,
    LAMP_PX,
    LAMP_R,
    PARAM_AGENT_LABEL,
    PARAM_AGENT_NAME,
    PARAM_AVATAR_COLOR,
    PARAM_AVATAR_SHAPE,
    PARAM_SQUAD_SIZE,
    ROSTER,
    FakeRun,
    clip_name,
    lamp_rgba,
    look_from_name,
    normalize_color,
    seed_for,
)
from agent_faces import (
    FACE_R,
    ClusterSprite,
    Gaze,
    fmt_tokens,
    follow_vector,
    item_screen_origin,
    mouse_screen,
    normalize_shape,
)

DEFAULT_WIDTH = 232
DEFAULT_HEIGHT = 120

CLUSTER_W = 96
CLUSTER_H = 64

SQUAD_MIN = 2
SQUAD_MAX = 6
SQUAD_DEFAULT = 4
DEFAULT_LABEL = "SQUAD"

SQUAD_NAMES: tuple[str, ...] = ("Research", "Ops", "Comms", "Build")

_NAME_SEQ = 0

_LIVE: dict[str, "SquadNode"] = {}


def next_squad_name() -> str:
    """The next squad on the board. Consecutive drops read as different crews."""
    global _NAME_SEQ
    name = SQUAD_NAMES[_NAME_SEQ % len(SQUAD_NAMES)]
    _NAME_SEQ += 1
    return name


def clamp_size(value: object) -> int:
    try:
        size = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return SQUAD_DEFAULT
    return max(SQUAD_MIN, min(SQUAD_MAX, size))


def member_looks(size: int) -> list[tuple[str, str]]:
    """Looks for a huddle, cycling the roster past the two officers."""
    pool = ROSTER[2:] or ROSTER
    return [
        (pool[index % len(pool)][2], pool[index % len(pool)][3])
        for index in range(size)
    ]


class SquadNode:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        values = coerce_parameters(parameters)
        given_name = str(values.get(PARAM_AGENT_NAME, "")).strip()
        name = given_name or next_squad_name()
        self._name = clip_name(name)
        self._full_name = " ".join(name.split())
        self._raw_label = str(values.get(PARAM_AGENT_LABEL) or DEFAULT_LABEL).strip()
        self._label = self._raw_label.upper()
        self._size = clamp_size(values.get(PARAM_SQUAD_SIZE, SQUAD_DEFAULT))

        looks = member_looks(self._size)
        if given_name:
            looks[0] = look_from_name(self._full_name)
        shape_override = str(values.get(PARAM_AVATAR_SHAPE, "")).strip()
        color_override = str(values.get(PARAM_AVATAR_COLOR, "")).strip()
        if shape_override:
            lead = normalize_shape(shape_override)
            looks = [(lead, color) for _shape, color in looks]
        if color_override:
            lead = normalize_color(color_override)
            looks = [(shape, lead) for shape, _color in looks]
        self._looks = looks
        self._shape = looks[0][0]
        self._color = looks[0][1]

        seed = seed_for(self._full_name)
        self._run = FakeRun(seed)
        self._gazes = [
            Gaze(random.Random(seed ^ (0x5EED + index * 977)))
            for index in range(self._size)
        ]
        self._sprite: ClusterSprite | None = None
        self._handlers: int | str | None = None
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._clock = 0.0
        self._tokens_text = ""

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def _spacer(self, suffix: str, width: float, height: float) -> None:
        tag = self._tag(suffix)
        dpg.add_spacer(width=width, height=height, tag=tag)
        self._layout.record(tag, width, height)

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
            node="squad",
            on_pulse=self.wake,
            caption="",
        )
        with self._layout, dpg.node_attribute(
            parent=parent, attribute_type=dpg.mvNode_Attr_Static
        ) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            with dpg.group(horizontal=True):
                self._spacer("edge_pad", EDGE_PAD, EDGE_PAD)
                with dpg.group(tag=self._tag("faces_hit")):
                    dpg.add_drawlist(
                        width=CLUSTER_W,
                        height=CLUSTER_H,
                        tag=self._tag("faces"),
                    )
                self._layout.record(self._tag("faces"), CLUSTER_W, CLUSTER_H)
                self._spacer("face_gap", FACE_GAP, FACE_GAP)
                with dpg.group():
                    self._spacer("column_lift", COLUMN_LIFT, COLUMN_LIFT)
                    dpg.add_text(self._name, tag=self._tag("name"), color=PAPER)
                    dpg.add_text(self._label, tag=self._tag("label"), color=MUTED)
                    dpg.add_text(
                        self._count_text(),
                        tag=self._tag("count"),
                        color=MUTED,
                    )
                    self._spacer("stack_gap", 2, 2)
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
                        self._spacer("lamp_gap", LAMP_GAP, LAMP_GAP)
                        dpg.add_text(
                            fmt_tokens(0),
                            tag=self._tag("tokens"),
                            color=MUTED,
                        )
        add_wildcard_pin(tag_prefix, role="out", node="squad", caption="")

        self._sprite = ClusterSprite(
            self._tag("faces"),
            self._tag("cluster"),
            self._looks,
            seed=seed_for(self._full_name),
        )
        self._sprite.build()

        self._bind_face_click()
        # A drawlist only accepts draw items as children, so the tooltip hangs on
        # the group wrapping it.
        self._tooltip(self._tag("faces_hit"), "click to wake")
        self._tooltip(
            self._tag("lamp_hit"),
            self._run.state,
            tip_tag=self._tag("lamp_tip"),
        )
        self._tooltip(self._tag("tokens"), "tokens spent this session")
        self._tooltip(self._tag("count"), "agents folded into this squad")
        if self._name != self._full_name:
            self._tooltip(self._tag("name"), self._full_name)

        self._tokens_text = fmt_tokens(0)
        dpg.set_item_user_data(parent, self.attach())
        _LIVE[tag_prefix] = self
        self.evaluate(0.0)

    def _count_text(self) -> str:
        return f"{self._size} agents"

    def _bind_face_click(self) -> None:
        with dpg.item_handler_registry(tag=self._tag("faces_handlers")) as registry:
            dpg.add_item_clicked_handler(callback=self._on_face_clicked)
        self._handlers = registry
        dpg.bind_item_handler_registry(self._tag("faces"), registry)

    def _tooltip(self, tag: str, text: str, *, tip_tag: str | None = None) -> None:
        with dpg.tooltip(tag):
            if tip_tag is None:
                dpg.add_text(text, color=MUTED)
            else:
                dpg.add_text(text, color=MUTED, tag=tip_tag)

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            bus.attach(
                key,
                evaluate=self.evaluate,
                apply_zoom=self._layout.apply_zoom,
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
        self._paint_faces(dt, now, zoom)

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

    def _paint_faces(self, dt: float, now: float, zoom: float) -> None:
        if self._sprite is None:
            return
        cx = CLUSTER_W * 0.5 * zoom
        cy = CLUSTER_H * 0.5 * zoom
        radius = FACE_R * zoom
        follow = self._follow(cx, cy, radius)
        for gaze in self._gazes:
            gaze.update(dt, now, follow)
        self._sprite.paint(
            cx,
            cy,
            radius,
            gazes=self._gazes,
            glow=self._run.glow,
            now=now,
        )

    def _follow(self, cx: float, cy: float, radius: float):
        origin = item_screen_origin(self._tag("faces"))
        if origin is None:
            return None
        mouse = mouse_screen()
        if mouse is None:
            return None
        center = (origin[0] + cx, origin[1] + cy)
        return follow_vector(center, mouse, radius)

    def _sync_state_text(self) -> None:
        tag = self._tag("lamp_tip")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, self._run.state)

    # --- actions ---

    def wake(self) -> None:
        """Start a fake run for the whole squad, or acknowledge attention."""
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
            PARAM_SQUAD_SIZE: str(self._size),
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
    SquadNode(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def wake(tag_prefix: str) -> None:
    """WAKE. Start a fake run for this squad, or acknowledge attention."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return
    node.wake()


def status(tag_prefix: str) -> dict:
    """STATUS. State, tokens, and look of this squad. Empty when not hosted."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    return node.status()


def read_parameters(tag_prefix: str) -> dict[str, str]:
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    return node.parameters()
