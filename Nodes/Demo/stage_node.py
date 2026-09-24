"""MegaDesk.nodes entry point for STAGE (FE-only demo)."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
from megadesk_contracts import BeSpec, FeSpec

from demo.stage import StageRuntime


def build_ui(parent: str, *, tag_prefix: str, width: int, height: int) -> None:
    runtime = StageRuntime(tag_prefix)
    runtime.draw(parent)
    dpg.set_item_user_data(parent, runtime.attach())


def get_fe_spec() -> FeSpec | None:
    return FeSpec(
        name="stage",
        description="Cinema. Patch signal, color, and gate in.",
        icon=None,
        default_width=340,
        default_height=360,
        build=build_ui,
        native_graph=True,
    )


def get_be_spec() -> BeSpec | None:
    return None
