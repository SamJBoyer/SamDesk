"""PULSE — simple oscillator source."""

from __future__ import annotations

import math
import random
from collections import deque

import dearpygui.dearpygui as dpg
from megadesk_contracts import layout
from megadesk_contracts.cables import current_graph
from megadesk_contracts.chrome import CHROME, GATE, HAIRLINE, MUTED, SIGNAL

from .base import DemoRuntime

SPARK_H = 36


class PulseRuntime(DemoRuntime):
    key = "oscillator"

    def __init__(self, tag_prefix: str) -> None:
        super().__init__(tag_prefix)
        self.spark: deque[float] = deque([0.0] * 64, maxlen=64)
        self._layout = layout.LayoutScope()

    def draw(self, parent: str) -> None:
        with self._layout:
            with self.static(parent) as body:
                dpg.bind_item_theme(body, layout.node_body_theme())
                wave = self.widget("wave")
                dpg.add_combo(
                    ("sine", "square", "saw", "triangle", "pulse", "noise"),
                    parent=body,
                    default_value="sine",
                    tag=wave,
                    width=layout.W_M,
                    label="",
                )
                self._layout.record(wave, layout.W_M)
                layout.tooltip(wave, "wave")
                freq = self.widget("freq")
                dpg.add_slider_float(
                    parent=body,
                    tag=freq,
                    label="",
                    default_value=0.45,
                    min_value=0.05,
                    max_value=6.0,
                    width=layout.W_XS,
                    format="%.2f Hz",
                )
                self._layout.record(freq, layout.W_XS)
                layout.tooltip(freq, "frequency")
                amp = self.widget("amp")
                dpg.add_slider_float(
                    parent=body,
                    tag=amp,
                    label="",
                    default_value=0.85,
                    min_value=0.05,
                    max_value=1.2,
                    width=layout.W_XS,
                )
                self._layout.record(amp, layout.W_XS)
                layout.tooltip(amp, "amplitude")
                spark = self.widget("spark")
                dpg.add_drawlist(
                    parent=body, tag=spark, width=layout.W_M, height=SPARK_H
                )
                self._layout.record(spark, layout.W_M, SPARK_H)
                self._ensure_spark()
                self._paint_spark()
        with self.pin(parent, "signal", "out", "signal"):
            dpg.add_text("signal    ", color=SIGNAL)
        with self.pin(parent, "gate", "out", "gate"):
            dpg.add_text("gate      ", color=GATE)

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def on_zoom(self, zoom: float) -> None:
        self._layout.apply_zoom(zoom)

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
        self._paint_spark()

    def _spark_part(self, name: str) -> str:
        return self.widget(f"spark_{name}")

    def _ensure_spark(self) -> None:
        tag = self.widget("spark")
        if not dpg.does_item_exist(tag) or dpg.does_item_exist(self._spark_part("line")):
            return
        dpg.draw_rectangle(
            (0, 0),
            (layout.W_M, SPARK_H),
            parent=tag,
            tag=self._spark_part("frame"),
            color=HAIRLINE,
            fill=CHROME,
        )
        dpg.draw_line(
            (0, SPARK_H / 2),
            (layout.W_M, SPARK_H / 2),
            parent=tag,
            tag=self._spark_part("zero"),
            color=HAIRLINE,
        )
        dpg.draw_polyline(
            [(0, 0), (1, 1)],
            parent=tag,
            tag=self._spark_part("line"),
            color=SIGNAL,
        )
        dpg.draw_text(
            (6, 3),
            "live",
            parent=tag,
            tag=self._spark_part("live"),
            color=MUTED,
            size=13,
        )

    def _paint_spark(self) -> None:
        """Update the live trace inside the 216×36 spark well."""
        self._ensure_spark()
        frame = self._spark_part("frame")
        if not dpg.does_item_exist(frame):
            return
        cfg = dpg.get_item_configuration(self.widget("spark"))
        width = float(cfg.get("width") or layout.W_M)
        height = float(cfg.get("height") or SPARK_H)
        if width <= 1 or height <= 1:
            return
        scale = height / SPARK_H
        stroke = max(1, int(round(scale)))
        dpg.configure_item(
            frame, pmin=(0, 0), pmax=(width, height), thickness=stroke
        )
        samples = list(self.spark)
        count = len(samples)
        if count < 2:
            return
        lo = min(samples)
        hi = max(samples)
        span = hi - lo
        if span < 1e-3:
            mid = (lo + hi) / 2.0
            lo, hi = mid - 1.0, mid + 1.0
        else:
            pad = span * 0.12
            lo -= pad
            hi += pad
        span = hi - lo

        def y_of(value: float) -> float:
            t = (float(value) - lo) / span
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
            return height - t * height

        zero = y_of(0.0)
        dpg.configure_item(
            self._spark_part("zero"),
            p1=(0, zero),
            p2=(width, zero),
            thickness=stroke,
            show=lo < 0.0 < hi,
        )
        points = [
            [width * i / (count - 1), y_of(value)] for i, value in enumerate(samples)
        ]
        dpg.configure_item(
            self._spark_part("line"),
            points=points,
            thickness=max(1.0, 1.5 * scale),
        )
        dpg.configure_item(
            self._spark_part("live"),
            pos=(6 * scale, 3 * scale),
            size=max(8, int(round(13 * scale))),
        )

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
