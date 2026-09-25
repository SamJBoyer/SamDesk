"""STAGE — complex live cinema destination."""

from __future__ import annotations

import math
import random
from collections import deque
from dataclasses import dataclass

import dearpygui.dearpygui as dpg
from megadesk_contracts import layout
from megadesk_contracts.cables import current_graph
from megadesk_contracts.chrome import COLOR, GATE, MUTED, SIGNAL, shift_hue
from megadesk_contracts.zoom import scaled_size

from .base import DemoRuntime

STAGE_W, STAGE_H = layout.W_XL, 210
PLOT_H = 92


@dataclass
class Particle:
    x: float
    y: float
    vx: float
    vy: float
    life: float
    max_life: float
    size: float
    hue: float = 0.0


@dataclass
class Ripple:
    radius: float
    life: float


class StageRuntime(DemoRuntime):
    key = "stage"

    def __init__(self, tag_prefix: str) -> None:
        super().__init__(tag_prefix)
        self.wave_x = list(range(180))
        self.wave_y: deque[float] = deque([0.0] * 180, maxlen=180)
        self.particles: list[Particle] = []
        self.ripples: list[Ripple] = []
        self.eq: list[float] = [0.08] * 18
        self.prev_gate = 0.0
        self.view_w = STAGE_W
        self.view_h = STAGE_H
        self._layout = layout.LayoutScope()

    def draw(self, parent: str) -> None:
        with self.pin(parent, "signal", "in", "signal"):
            dpg.add_text("signal", color=SIGNAL)
        with self.pin(parent, "color", "in", "color"):
            dpg.add_text("color", color=COLOR)
        with self.pin(parent, "gate", "in", "gate"):
            dpg.add_text("gate", color=GATE)
        with self._layout, self.static(parent) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            layout.combo(
                body,
                self.widget("scene"),
                ("orbits", "barrage", "ripples", "eq"),
                layout.W_L,
                default_value="orbits",
                tooltip="scene",
            )
            self._slider(body, "trail", 0.35, 0.0, 0.92)
            self._slider(body, "scale", 1.0, 0.35, 2.2)
            dpg.add_checkbox(
                parent=body, tag=self.widget("bloom"), label="", default_value=True
            )
            layout.tooltip(self.widget("bloom"), "bloom")
            with dpg.plot(
                parent=body,
                tag=self.widget("plot"),
                height=PLOT_H,
                width=STAGE_W,
                no_title=True,
                no_menus=True,
                no_box_select=True,
                no_mouse_pos=True,
                no_inputs=True,
            ):
                xaxis = dpg.add_plot_axis(
                    dpg.mvXAxis, no_label=True, no_tick_labels=True, no_gridlines=True
                )
                dpg.set_axis_limits(xaxis, 0, 179)
                with dpg.plot_axis(
                    dpg.mvYAxis, no_label=True, no_tick_labels=True, no_gridlines=False
                ) as yaxis:
                    dpg.set_axis_limits(yaxis, -1.15, 1.15)
                    dpg.add_line_series(
                        self.wave_x, list(self.wave_y), tag=self.widget("series")
                    )
            self._layout.record(self.widget("plot"), STAGE_W, PLOT_H)
            dpg.add_drawlist(
                parent=body, tag=self.widget("view"), width=STAGE_W, height=STAGE_H
            )
            self._layout.record(self.widget("view"), STAGE_W, STAGE_H)
            dpg.add_text("", parent=body, tag=self.widget("readout"), color=MUTED)

    def _slider(
        self, parent: str, name: str, default: float, lo: float, hi: float
    ) -> None:
        tag = self.widget(name)
        dpg.add_slider_float(
            parent=parent,
            tag=tag,
            label="",
            default_value=default,
            min_value=lo,
            max_value=hi,
            width=layout.W_S,
        )
        self._layout.record(tag, layout.W_S)
        layout.tooltip(tag, name)

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def on_zoom(self, zoom: float) -> None:
        self._layout.apply_zoom(zoom)
        self.view_w = scaled_size(STAGE_W, zoom)
        self.view_h = scaled_size(STAGE_H, zoom)

    def evaluate(self, dt: float) -> None:
        bus = current_graph()
        if bus is None:
            return
        sig = bus.read(self.pin_id("signal", "in"), 0.0)
        col = bus.read(self.pin_id("color", "in"), (90, 100, 120, 255))
        if not bus.connected(self.pin_id("color", "in")):
            col = (90, 100, 120, 255)
        gate = bus.read(self.pin_id("gate", "in"), 0.0)

        self.wave_y.append(sig)
        dpg.set_value(self.widget("series"), [self.wave_x, list(self.wave_y)])

        edge = gate > 0.5 and self.prev_gate <= 0.5
        self.prev_gate = gate
        scene = dpg.get_value(self.widget("scene"))
        scale = dpg.get_value(self.widget("scale"))
        bloom = dpg.get_value(self.widget("bloom"))
        trail = dpg.get_value(self.widget("trail"))

        self._step_particles(scene, sig, gate, edge, dt, bus.clock)
        self._draw_stage(scene, sig, col, gate, scale, bloom, trail, bus.clock)
        dpg.set_value(
            self.widget("readout"),
            f"in  {sig:+.2f}    #{col[0]:02x}{col[1]:02x}{col[2]:02x}    "
            f"{'GATE' if gate > 0.5 else '····'}",
        )

    def _step_particles(
        self, scene: str, sig: float, gate: float, edge: bool, dt: float, clock: float
    ) -> None:
        if scene == "barrage":
            spawn = 14 if edge else (2 if gate > 0.5 else 0)
            for _ in range(spawn):
                self.particles.append(
                    Particle(
                        x=self.view_w * 0.5 + random.uniform(-18, 18),
                        y=self.view_h - 8,
                        vx=random.uniform(-70, 70) + sig * 40,
                        vy=random.uniform(-220, -120) - abs(sig) * 80,
                        life=1.0,
                        max_life=1.0,
                        size=random.uniform(2.0, 4.4),
                        hue=random.uniform(-20, 20),
                    )
                )
            alive = []
            for p in self.particles:
                p.vy += 280 * dt
                p.x += p.vx * dt
                p.y += p.vy * dt
                p.life -= dt * 0.85
                if p.life > 0 and -10 < p.x < self.view_w + 10 and p.y < self.view_h + 12:
                    alive.append(p)
            self.particles = alive[-220:]

        elif scene == "ripples":
            if edge:
                self.ripples.append(Ripple(radius=6.0, life=1.0))
            kept = []
            for ripple in self.ripples:
                ripple.radius += (90 + abs(sig) * 80) * dt
                ripple.life -= dt * 0.55
                if ripple.life > 0:
                    kept.append(ripple)
            self.ripples = kept[-12:]

        elif scene == "eq":
            energy = abs(sig)
            for i in range(len(self.eq)):
                harmonic = abs(math.sin(clock * (2.2 + i * 0.35) + i))
                target = energy * (0.35 + 0.65 * harmonic) * (1.0 - i / 28)
                if edge:
                    target = min(1.0, target + 0.55)
                self.eq[i] += (target - self.eq[i]) * min(1.0, dt * 10)
                self.eq[i] *= 0.96

    def _draw_stage(
        self, scene: str, sig: float, col, gate: float, scale: float, bloom: bool, trail: float, clock: float
    ) -> None:
        parent = self.widget("view")
        dpg.delete_item(parent, children_only=True)
        fade = int(18 + trail * 40)
        dpg.draw_rectangle(
            (0, 0), (self.view_w, self.view_h), fill=(6, 8, 14, 255), color=(0, 0, 0, 0), parent=parent
        )
        dpg.draw_rectangle(
            (1, 1),
            (self.view_w - 1, self.view_h - 1),
            fill=(8, 10, 16, fade),
            color=(40, 48, 64, 90),
            rounding=4,
            parent=parent,
        )

        cx, cy = self.view_w * 0.5, self.view_h * 0.5
        rgb = col[:3]
        if scene == "orbits":
            self._draw_orbits(parent, cx, cy, sig, rgb, gate, scale, bloom, clock)
        elif scene == "barrage":
            self._draw_barrage(parent, rgb, bloom)
        elif scene == "ripples":
            self._draw_ripples(parent, cx, cy, sig, rgb, scale, bloom)
        else:
            self._draw_eq(parent, rgb, scale, bloom)

        if gate > 0.5:
            dpg.draw_rectangle(
                (2, 2),
                (self.view_w - 2, self.view_h - 2),
                color=(255, 255, 255, 50),
                thickness=1.5,
                parent=parent,
            )

    def _draw_orbits(self, parent, cx, cy, sig, rgb, gate, scale, bloom, clock) -> None:
        for ring in range(5):
            radius = (22 + ring * 16 + abs(sig) * 18) * scale
            dpg.draw_ellipse(
                (cx - radius, cy - radius * 0.62),
                (cx + radius, cy + radius * 0.62),
                color=(*rgb, 28 + ring * 8),
                thickness=1.1,
                parent=parent,
            )
        count = 14
        for i in range(count):
            ang = clock * (0.55 + i * 0.045) + i * (math.tau / count)
            rad = (30 + (i % 5) * 14 + sig * 20) * scale
            x = cx + math.cos(ang) * rad
            y = cy + math.sin(ang) * rad * 0.60
            size = (2.1 + abs(sig) * 2.6) * (0.85 + 0.15 * scale)
            color = shift_hue(rgb, i * 8, value=1.0)
            if bloom:
                dpg.draw_circle(
                    (x, y), size * 2.4, fill=(*color[:3], 28), color=(0, 0, 0, 0), parent=parent
                )
            dpg.draw_circle(
                (x, y), size, fill=(*color[:3], 230), color=(255, 255, 255, 40), parent=parent
            )
        core = 5 + abs(sig) * 10
        dpg.draw_circle((cx, cy), core, fill=(*rgb, 180), color=(255, 255, 255, 60), parent=parent)
        if gate > 0.5:
            dpg.draw_circle((cx, cy), core + 16, color=(255, 255, 255, 140), thickness=2, parent=parent)

    def _draw_barrage(self, parent, rgb, bloom) -> None:
        dpg.draw_line(
            (20, self.view_h - 10),
            (self.view_w - 20, self.view_h - 10),
            color=(40, 48, 62, 160),
            thickness=2,
            parent=parent,
        )
        for p in self.particles:
            fade = p.life / p.max_life
            color = shift_hue(rgb, p.hue, value=0.5 + 0.5 * fade)
            if bloom:
                dpg.draw_circle(
                    (p.x, p.y),
                    p.size * 3.0,
                    fill=(*color[:3], int(22 * fade)),
                    color=(0, 0, 0, 0),
                    parent=parent,
                )
            dpg.draw_circle(
                (p.x, p.y),
                p.size,
                fill=(*color[:3], int(240 * fade)),
                color=(255, 255, 255, int(40 * fade)),
                parent=parent,
            )

    def _draw_ripples(self, parent, cx, cy, sig, rgb, scale, bloom) -> None:
        dpg.draw_circle(
            (cx, cy), 4 + abs(sig) * 6, fill=(*rgb, 200), color=(255, 255, 255, 50), parent=parent
        )
        for ripple in self.ripples:
            alpha = int(160 * ripple.life)
            rad = ripple.radius * scale
            dpg.draw_circle((cx, cy), rad, color=(*rgb, alpha), thickness=2.0, parent=parent)
            if bloom:
                dpg.draw_circle(
                    (cx, cy), rad * 0.86, color=(*rgb, int(alpha * 0.35)), thickness=6, parent=parent
                )
            dpg.draw_circle(
                (cx, cy),
                max(2, rad * 0.18),
                color=(*shift_hue(rgb, 40)[:3], int(alpha * 0.5)),
                thickness=1,
                parent=parent,
            )

    def _draw_eq(self, parent, rgb, scale, bloom) -> None:
        n = len(self.eq)
        gap = 3
        usable = self.view_w - 24
        bw = max(6, (usable - gap * (n - 1)) / n)
        base = self.view_h - 16
        for i, height_n in enumerate(self.eq):
            x = 12 + i * (bw + gap)
            height = max(4, height_n * (self.view_h - 36) * scale)
            color = shift_hue(rgb, i * 7)
            y0 = base - height
            if bloom:
                dpg.draw_rectangle(
                    (x - 2, y0 - 4),
                    (x + bw + 2, base),
                    fill=(*color[:3], 24),
                    color=(0, 0, 0, 0),
                    parent=parent,
                )
            dpg.draw_rectangle(
                (x, y0),
                (x + bw, base),
                fill=(*color[:3], 230),
                color=(255, 255, 255, 25),
                rounding=2,
                parent=parent,
            )
