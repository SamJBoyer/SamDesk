"""MegaDesk.nodes entry point for CHROMA (FE-only demo)."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
from megadesk_contracts import BeSpec, FeSpec

from demo.chroma import ChromaRuntime


def build_ui(parent: str, *, tag_prefix: str, width: int, height: int) -> None:
    runtime = ChromaRuntime(tag_prefix)
    runtime.draw(parent)
    dpg.set_item_user_data(parent, runtime.attach())


def get_fe_spec() -> FeSpec | None:
    return FeSpec(
        name="chroma",
        description="Alchemy. Signal drives hue; gate flashes.",
        icon=None,
        default_width=240,
        default_height=280,
        build=build_ui,
        native_graph=True,
    )


def get_be_spec() -> BeSpec | None:
    return None
