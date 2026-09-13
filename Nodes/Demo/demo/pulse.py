"""PULSE — simple oscillator source."""

from __future__ import annotations

import math
import random
from collections import deque

import dearpygui.dearpygui as dpg
from megadesk_contracts.cables import current_graph
from megadesk_contracts.chrome import GATE, SIGNAL

from .base import DemoRuntime

SPARK_W, SPARK_H = 216, 36


class PulseRuntime(DemoRuntime):
    key = "oscillator"

    def __init__(self, tag_prefix: str) -> None:
        super().__init__(tag_prefix)
        self.spark: deque[float] = deque([0.0] * 64, maxlen=64)

    def draw(self, parent: str) -> None:
        with self.static(parent):
            dpg.add_combo(
                ("sine", "square", "saw", "triangle", "pulse", "noise"),
                default_value="sine",
                tag=self.widget("wave"),
                width=216,
                label="wave",
            )
            dpg.add_slider_float(
                tag=self.widget("freq"),
                label="freq",
                default_value=0.45,
                min_value=0.05,
                max_value=6.0,
                width=160,
                format="%.2f Hz",
            )
            dpg.add_slider_float(
                tag=self.widget("amp"),
                label="amp",
                default_value=0.85,
                min_value=0.05,
                max_value=1.2,
                width=160,
            )
            dpg.add_simple_plot(
                tag=self.widget("spark"),
                default_value=[0.0] * 64,
                width=SPARK_W,
                height=SPARK_H,
                overlay="live",
            )
        with self.pin(parent, "signal", "out", "signal"):
            dpg.add_text("signal    ", color=SIGNAL)
        with self.pin(parent, "gate", "out", "gate"):
            dpg.add_text("gate      ", color=GATE)

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return [
            (self.widget("wave"), 216, None),
            (self.widget("freq"), 160, None),
            (self.widget("amp"), 160, None),
            (self.widget("spark"), SPARK_W, SPARK_H),
        ]

    def evaluate(self, dt: float) -> None:
        bus = current_graph()
        if bus is None:
            return
        freq = dpg.get_value(self.widget("freq"))
        amp = dpg.get_value(self.widget("amp"))
        wave = dpg.get_value(self.widget("wave"))
        signal = self._osc(wave, bus.clock * freq) * amp
        gate = 1.0 if signal > 0.55 else 0.0
        bus.write(self.pin_id("signal", "out"), signal)
        bus.write(self.pin_id("gate", "out"), gate)
        self.spark.append(signal)
        dpg.set_value(self.widget("spark"), list(self.spark))

    def _osc(self, wave: str, phase: float) -> float:
        p = phase % 1.0
        if wave == "sine":
            return math.sin(p * math.tau)
        if wave == "square":
            return 1.0 if p < 0.5 else -1.0
        if wave == "saw":
            return p * 2.0 - 1.0
        if wave == "triangle":
            return 1.0 - 4.0 * abs(p - 0.5)
        if wave == "pulse":
            return 1.0 if p < 0.18 else -0.35
        return (random.random() * 2.0 - 1.0) * 0.85
