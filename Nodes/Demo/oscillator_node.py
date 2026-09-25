"""MegaDesk.nodes entry point for OSCILLATOR (FE-only Aether demo)."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
from megadesk_contracts import BeSpec, FeSpec

from demo.pulse import PulseRuntime


def build_ui(parent: str, *, tag_prefix: str, width: int, height: int) -> None:
    runtime = PulseRuntime(tag_prefix)
    runtime.draw(parent)
    dpg.set_item_user_data(parent, runtime.attach())


def get_fe_spec() -> FeSpec | None:
    return FeSpec(
        name="oscillator",
        description="Oscillator. Signal and gate out.",
        icon=None,
        default_width=236,
        default_height=246,
        build=build_ui,
        native_graph=True,
    )


def get_be_spec() -> BeSpec | None:
    return None
