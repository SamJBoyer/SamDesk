"""SamDesk.nodes entry point for Model (FE-only MODEL source)."""

from __future__ import annotations

from typing import Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters

from model_actions import ACTIONS, PINS, SUMMARY

from model_app import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    build_ui,
    list_models,
    read_parameters,
    select_model,
    short_list,
    use_model,
)

PARAMETERS = load_parameter_names(__file__)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="Model",
        description="MODEL source. Search the catalog, queue a model, click a row to broadcast it.",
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


__all__ = [
    "get_be_spec",
    "get_fe_spec",
    "list_models",
    "select_model",
    "short_list",
    "use_model",
]
