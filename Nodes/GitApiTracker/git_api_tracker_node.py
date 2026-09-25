"""MegaDesk.nodes entry point for Git API Tracker (FE-only POLL meter)."""

from __future__ import annotations

from typing import Mapping, Optional

from megadesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters

from git_api_tracker_app import DEFAULT_HEIGHT, DEFAULT_WIDTH, build_ui, refresh

PARAMETERS = load_parameter_names(__file__)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="git_api_tracker",
        description="Hourly GitHub requests left. A POLL input refreshes once.",
        icon=None,
        default_width=DEFAULT_WIDTH,
        default_height=DEFAULT_HEIGHT,
        build=build,
        parameters=PARAMETERS,
        native_graph=True,
    )


def get_be_spec() -> BeSpec | None:
    return None


__all__ = ["get_be_spec", "get_fe_spec", "refresh"]
