"""MegaDesk.nodes entry point for Squad (FE-only crew folded into one node)."""

from __future__ import annotations

from typing import Mapping, Optional

from megadesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters

from squad_app import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    build_ui,
    read_parameters,
    status,
    wake,
)

PARAMETERS = load_parameter_names(__file__)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="squad",
        description="Squad. A crew folded into one node.",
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


__all__ = ["get_be_spec", "get_fe_spec", "status", "wake"]
