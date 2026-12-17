"""Pulse view: the timer row and the tap pad. Logic lives in ``pulse_model``.

The view renders the model's state (``timer_on``, ``seconds``, ``pulses``)
and forwards input: the pad and the public ``pulse`` call send ``PULSE``; the
checkbox and the seconds field send ``set_timer``. A widget can change with
no callback (a test or a tool sets it), so :meth:`PulseNode.frame` forwards
an edit it sees. The pad flash is view-only motion, started by a new pulse.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_ui import layout
from samdesk_ui.cables import add_when_pin
from samdesk_ui.hosted_model import ModelView
from samdesk_contracts.chrome import BUTTON, GATE, MUTED

from pulse_model import (  # noqa: F401 - re-exported for older callers
    DEFAULT_INTERVAL,
    MAX_INTERVAL,
    MIN_INTERVAL,
    PARAM_TIMER_ON,
    PARAM_TIMER_SEC,
    PulseModel,
    clamp_interval,
)

ROW_H = layout.ROW_H
TIMER_W = layout.W_XS
PULSE_W = layout.W_XS
DEFAULT_WIDTH = layout.W_L + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = ROW_H + 2 * layout.NODE_PADDING[1]
FLASH_SEC = 0.16

_LIVE: dict[str, "PulseNode"] = {}


class PulseNode(ModelView):
    model_class = PulseModel

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        self._flash = 0.0
        self._pulses_seen: Optional[int] = None
        self._timer_seen: Optional[tuple[bool, float]] = None
        self._idle_theme: int | str | None = None
        self._hot_theme: int | str | None = None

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
        state = self.state()
        self._idle_theme = self._pad_theme(BUTTON)
        self._hot_theme = self._pad_theme(GATE)

        add_when_pin(tag_prefix, role="in", node="Pulse", caption="")
        with self._layout, dpg.node_attribute(
            parent=parent, attribute_type=dpg.mvNode_Attr_Static
        ) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            with layout.row(body, self._tag("timer_row")):
                dpg.add_checkbox(
                    tag=self._tag("timer_on"),
                    default_value=bool(state["timer_on"]),
                    label="",
                )
                self._tooltip(self._tag("timer_on"), "arm the timer")
                dpg.add_input_float(
                    tag=self._tag("timer"),
                    default_value=float(state["seconds"]),
                    width=TIMER_W,
                    min_value=MIN_INTERVAL,
                    max_value=MAX_INTERVAL,
                    step=0.1,
                    step_fast=10.0,
                    format="%.2f",
                    label="",
                )
                self._layout.record(self._tag("timer"), TIMER_W)
                self._tooltip(self._tag("timer"), "seconds between pulses")
                dpg.add_button(
                    tag=self._tag("pulse"),
                    label="tap",
                    width=PULSE_W,
                    height=ROW_H,
                    callback=self._on_pad,
                )
                self._layout.record(self._tag("pulse"), PULSE_W, ROW_H)
                self._tooltip(self._tag("pulse"), "fire a pulse")
        add_when_pin(tag_prefix, role="out", node="Pulse", caption="")
        dpg.bind_item_theme(self._tag("pulse"), self._idle_theme)
        _LIVE[tag_prefix] = self
        dpg.set_item_user_data(parent, self.attach())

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

    # --- view ---------------------------------------------------------------

    def render(self, state: dict[str, Any]) -> None:
        pulses = int(state.get("pulses", 0))
        if self._pulses_seen is not None and pulses != self._pulses_seen:
            self._flash = 1.0
        self._pulses_seen = pulses
        on = bool(state.get("timer_on"))
        seconds = float(state.get("seconds", DEFAULT_INTERVAL))
        if dpg.does_item_exist(self._tag("timer_on")):
            dpg.set_value(self._tag("timer_on"), on)
        if dpg.does_item_exist(self._tag("timer")):
            dpg.set_value(self._tag("timer"), seconds)
            self._timer_seen = (on, float(dpg.get_value(self._tag("timer"))))
        self._paint_pad()

    def frame(self, dt: float) -> None:
        self._flash = max(0.0, self._flash - dt / FLASH_SEC)
        self._paint_pad()
        self._forward_timer()

    def _forward_timer(self) -> None:
        """Send ``set_timer`` when the checkbox or the field differs from what was last drawn."""
        on_tag, timer_tag = self._tag("timer_on"), self._tag("timer")
        if not (dpg.does_item_exist(on_tag) and dpg.does_item_exist(timer_tag)):
            return
        seen = (bool(dpg.get_value(on_tag)), float(dpg.get_value(timer_tag)))
        if seen == self._timer_seen:
            return
        self._timer_seen = seen
        self.request("set_timer", on=seen[0], seconds=seen[1])

    def pulse(self) -> None:
        """PULSE on the hosted model."""
        self.request("PULSE")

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
        super().shutdown()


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
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    node._forward_timer()
    return node.hosted.parameters()
