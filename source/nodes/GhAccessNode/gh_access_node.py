"""SamDesk.nodes entry point for GH Access Node (FE-only GH output)."""

from __future__ import annotations

from typing import Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters

from gh_access_actions import ACTIONS, PINS, SUMMARY

from gh_access_app import DEFAULT_HEIGHT, DEFAULT_WIDTH, build_ui, read_parameters

PARAMETERS = load_parameter_names(__file__)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="GhAccessNode",
        description="GH Access Node. Broadcasts a repo URL on a repo pin and the selected branch on a target pin.",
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
