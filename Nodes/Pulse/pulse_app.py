"""Pulse — a WILDCARD timer and tap. Incoming WILDCARD calls PULSE."""

from __future__ import annotations

from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from megadesk_contracts import layout
from megadesk_contracts.cables import (
    add_wildcard_pin,
    current_graph,
    emit_wildcard,
)
from megadesk_contracts.chrome import BUTTON, GATE, MUTED
from megadesk_contracts.parameters import coerce_parameters

PARAM_TIMER_SEC = "TIMER_SEC"
PARAM_TIMER_ON = "TIMER_ON"

ROW_H = layout.ROW_H
TIMER_W = layout.W_XS
PULSE_W = layout.W_XS
DEFAULT_WIDTH = layout.W_L + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = ROW_H + 2 * layout.NODE_PADDING[1]
MIN_INTERVAL = 0.05
MAX_INTERVAL = 60.0
DEFAULT_INTERVAL = 1.0

_LIVE: dict[str, "PulseNode"] = {}


def _truthy(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _clamp_interval(value: object) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        seconds = DEFAULT_INTERVAL
    if seconds < MIN_INTERVAL:
        return MIN_INTERVAL
    if seconds > MAX_INTERVAL:
        return MAX_INTERVAL
    return seconds


class PulseNode:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        values = coerce_parameters(parameters)
        self._interval = _clamp_interval(values.get(PARAM_TIMER_SEC, DEFAULT_INTERVAL))
        self._timer_on = _truthy(values.get(PARAM_TIMER_ON, "0"))
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._busy = False
        self._flash = 0.0
        self._timer_acc = 0.0
        self._idle_theme: int | str | None = None
        self._hot_theme: int | str | None = None

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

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
        self._idle_theme = self._pad_theme(BUTTON)
        self._hot_theme = self._pad_theme(GATE)

        add_wildcard_pin(
            tag_prefix,
            role="in",
            node="pulse",
            on_pulse=self.pulse,
            caption="",
        )
        with self._layout, dpg.node_attribute(
            parent=parent, attribute_type=dpg.mvNode_Attr_Static
        ) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            with layout.row(body, self._tag("timer_row")):
                dpg.add_checkbox(
                    tag=self._tag("timer_on"),
                    default_value=self._timer_on,
                    label="",
                )
                self._tooltip(self._tag("timer_on"), "arm the timer")
                dpg.add_input_float(
                    tag=self._tag("timer"),
                    default_value=self._interval,
                    width=TIMER_W,
                    min_value=MIN_INTERVAL,
                    max_value=MAX_INTERVAL,
                    step=0.1,
                    format="%.2f",
                    label="",
                )
                self._layout.record(self._tag("timer"), TIMER_W)
                self._tooltip(self._tag("timer"), "seconds between pulses")
                dpg.add_button(
                    tag=self._tag("pulse"),
                    label="",
                    width=PULSE_W,
                    height=ROW_H,
                    callback=self._on_pad,
                )
                self._layout.record(self._tag("pulse"), PULSE_W, ROW_H)
                self._tooltip(self._tag("pulse"), "fire a pulse")
        add_wildcard_pin(tag_prefix, role="out", node="pulse", caption="")
        dpg.bind_item_theme(self._tag("pulse"), self._idle_theme)
        dpg.set_item_user_data(parent, self.attach())
        _LIVE[tag_prefix] = self

    def _pad_theme(self, face: tuple[int, int, int, int]):
        with dpg.theme() as theme:
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, face)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, GATE)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, GATE)
        return theme

    def _tooltip(self, tag: str, text: str) -> None:
        with dpg.tooltip(tag):
            dpg.add_text(text, color=MUTED)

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
                bind(f"{key}::wildcard.in", self.pulse)

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def evaluate(self, dt: float) -> None:
        self._flash = max(0.0, self._flash - dt / 0.16)
        self._paint_pad()
        if not dpg.does_item_exist(self._tag("timer_on")):
            return
        armed = bool(dpg.get_value(self._tag("timer_on")))
        if not armed:
            self._timer_acc = 0.0
            return
        interval = _clamp_interval(dpg.get_value(self._tag("timer")))
        self._timer_acc += dt
        while self._timer_acc >= interval:
            self._timer_acc -= interval
            self.pulse()

    def pulse(self) -> None:
        """Fire one pulse: flash the pad and emit on the WILDCARD source."""
        if self._busy:
            return
        self._busy = True
        try:
            self._flash = 1.0
            self._paint_pad()
            emit_wildcard(self._root_tag)
        finally:
            self._busy = False

    def _on_pad(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.pulse()

    def _paint_pad(self) -> None:
        tag = self._tag("pulse")
        theme = self._hot_theme if self._flash > 0.12 else self._idle_theme
        if theme is not None and dpg.does_item_exist(tag):
            dpg.bind_item_theme(tag, theme)

    def shutdown(self) -> None:
        for theme in (self._idle_theme, self._hot_theme):
            if theme is not None and dpg.does_item_exist(theme):
                dpg.delete_item(theme)
        self._idle_theme = None
        self._hot_theme = None
        _LIVE.pop(self._root_tag, None)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    PulseNode(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def pulse(tag_prefix: str) -> None:
    """PULSE. Fire one pulse on the hosted node identified by ``tag_prefix``."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return
    node.pulse()


def read_parameters(tag_prefix: str) -> dict[str, str]:
    timer_tag = f"{tag_prefix}::timer"
    arm_tag = f"{tag_prefix}::timer_on"
    out: dict[str, str] = {}
    if dpg.does_item_exist(timer_tag):
        out[PARAM_TIMER_SEC] = str(_clamp_interval(dpg.get_value(timer_tag)))
    if dpg.does_item_exist(arm_tag):
        out[PARAM_TIMER_ON] = "1" if dpg.get_value(arm_tag) else "0"
    return out
