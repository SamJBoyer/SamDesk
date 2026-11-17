"""SamDesk.nodes entry point for VisionBoard (FE-only)."""

from __future__ import annotations

from typing import Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters

from vision_board_actions import ACTIONS, PINS, SUMMARY

from vision_board_frontend.app import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    build_ui,
    read_parameters,
)

PARAMETERS = load_parameter_names(__file__)

NODE_NAME = "VisionBoard"


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    """FE spec, seeded with the board layout a graph saved for this member."""
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name=NODE_NAME,
        description="Sticky-note board with containers, pan and zoom.",
        icon=None,
        default_width=DEFAULT_WIDTH,
        default_height=DEFAULT_HEIGHT,
        build=build,
        parameters=PARAMETERS,
        read_parameters=read_parameters,
        native_graph=True,
        actions=ACTIONS,
        summary=SUMMARY,
        pins=PINS,
    )


def get_be_spec() -> BeSpec | None:
    return None


__all__ = ["get_be_spec", "get_fe_spec"]
