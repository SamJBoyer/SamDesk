"""CHROMA — mid-complexity color / envelope processor."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
from megadesk_contracts import layout
from megadesk_contracts.cables import current_graph
from megadesk_contracts.chrome import COLOR, GATE, SIGNAL, as_rgb, clamp, shift_hue

from .base import DemoRuntime

_SLIDERS = (
    ("drive", 0.85, 0.0, 1.6),
    ("glow", 0.55, 0.0, 1.4),
    ("sat", 1.05, 0.0, 1.6),
)


class ChromaRuntime(DemoRuntime):
    key = "chroma"

    def __init__(self, tag_prefix: str) -> None:
        super().__init__(tag_prefix)
        self._layout = layout.LayoutScope()

    def draw(self, parent: str) -> None:
        with self.pin(parent, "signal", "in", "signal"):
            dpg.add_text("drive", color=SIGNAL)
        with self.pin(parent, "tint", "in", "color"):
            dpg.add_text("tint", color=COLOR)
        with self.pin(parent, "flash", "in", "gate"):
            dpg.add_text("flash", color=GATE)
        with self._layout:
            with self.static(parent) as body:
                dpg.bind_item_theme(body, layout.node_body_theme())
                picker = self.widget("picker")
                dpg.add_color_edit(
                    tag=picker,
                    label="",
                    default_value=(72, 196, 255, 255),
                    no_alpha=True,
                    no_inputs=False,
                    no_label=True,
                    width=layout.W_M,
                )
                self._layout.record(picker, layout.W_M)
                layout.tooltip(picker, "tint")
                layout.combo(
                    body,
                    self.widget("blend"),
                    ("hue shift", "multiply", "add", "overlay"),
                    layout.W_M,
                    tooltip="blend",
                    default_value="hue shift",
                )
                for name, default, lo, hi in _SLIDERS:
                    tag = self.widget(name)
                    dpg.add_slider_float(
                        tag=tag,
                        label="",
                        default_value=default,
                        min_value=lo,
                        max_value=hi,
                        clamped=True,
                        width=layout.W_M,
                    )
                    self._layout.record(tag, layout.W_M)
                    layout.tooltip(tag, name)
                invert = self.widget("invert")
                dpg.add_checkbox(tag=invert, label="")
                layout.tooltip(invert, "invert envelope")
                swatch = self.widget("swatch")
                dpg.add_drawlist(tag=swatch, width=layout.W_M, height=22)
                self._layout.record(swatch, layout.W_M, 22)
        with self.pin(parent, "color", "out", "color"):
            dpg.add_text("color     ", color=COLOR)
        with self.pin(parent, "envelope", "out", "signal"):
            dpg.add_text("envelope  ", color=SIGNAL)

    def on_zoom(self, zoom: float) -> None:
        self._layout.apply_zoom(zoom)

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def evaluate(self, dt: float) -> None:
        bus = current_graph()
        if bus is None:
            return
        drive_in = bus.read(self.pin_id("signal", "in"), 0.0)
        flash = bus.read(self.pin_id("flash", "in"), 0.0)
        picker = as_rgb(dpg.get_value(self.widget("picker")))
        tinted = bus.read(self.pin_id("tint", "in"), picker)
        if not bus.connected(self.pin_id("tint", "in")):
            tinted = picker

        drive = dpg.get_value(self.widget("drive"))
        glow = dpg.get_value(self.widget("glow"))
        sat = dpg.get_value(self.widget("sat"))
        blend = dpg.get_value(self.widget("blend"))
        invert = dpg.get_value(self.widget("invert"))

        env = abs(drive_in)
        if invert:
            env = 1.0 - env
        env = clamp(env * 0.5 + 0.5 * env * drive)
        if flash > 0.5:
            env = clamp(env + 0.35)

        if blend == "hue shift":
            color = shift_hue(
                tinted,
                drive_in * drive * 140.0,
                saturation=sat,
                value=0.45 + glow * 0.7 * (0.35 + env),
            )
        elif blend == "multiply":
            k = 0.25 + env * glow
            color = shift_hue(
                (int(tinted[0] * k), int(tinted[1] * k), int(tinted[2] * k), 255),
                0,
                saturation=sat,
                value=1.0,
            )
        elif blend == "add":
            lift = int(80 * env * glow)
            color = shift_hue(
                (
                    min(255, tinted[0] + lift),
                    min(255, tinted[1] + lift),
                    min(255, tinted[2] + lift),
                    255,
                ),
                drive_in * 20,
                saturation=sat,
                value=1.0,
            )
        else:
            color = shift_hue(
                tinted,
                18 * drive_in,
                saturation=sat * (0.7 + env * 0.5),
                value=0.4 + env * glow,
            )

        bus.write(self.pin_id("color", "out"), color)
        bus.write(self.pin_id("envelope", "out"), env * (1.0 if drive_in >= 0 else -1.0))

        swatch = self.widget("swatch")
        cfg = dpg.get_item_configuration(swatch)
        width = cfg.get("width", 216)
        height = cfg.get("height", 22)
        rounding = max(1, int(round(3 * getattr(bus, "zoom", 1.0))))
        dpg.delete_item(swatch, children_only=True)
        dpg.draw_rectangle(
            (0, 0),
            (width, height),
            fill=color,
            color=(255, 255, 255, 30),
            rounding=rounding,
            parent=swatch,
        )
