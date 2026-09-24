"""MegaDesk.nodes entry point for VisionBoard (FE-only)."""

from __future__ import annotations

from typing import Mapping, Optional

from megadesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters

from vision_board_app import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    add_frame,
    add_note,
    build_ui,
    cycle_note,
    list_frames,
    list_notes,
    read_parameters,
    remove_frame,
    remove_note,
    set_frame,
    set_note,
)

PARAMETERS = load_parameter_names(__file__)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="vision_board",
        description="Vision board. Colored stickies grouped into frames.",
        icon=None,
        default_width=DEFAULT_WIDTH,
        default_height=DEFAULT_HEIGHT,
        build=build,
        parameters=PARAMETERS,
        read_parameters=read_parameters,
        native_graph=True,
    )


def get_be_spec() -> BeSpec | None:
    return None


__all__ = [
    "add_frame",
    "add_note",
    "cycle_note",
    "get_be_spec",
    "get_fe_spec",
    "list_frames",
    "list_notes",
    "remove_frame",
    "remove_note",
    "set_frame",
    "set_note",
]
