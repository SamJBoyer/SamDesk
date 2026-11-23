"""SamDesk.nodes entry point for Git Issue Builder (FE-only REPO input)."""

from __future__ import annotations

from typing import Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters

from issue_builder_actions import ACTIONS, PINS, SUMMARY

from issue_builder_app import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    build_ui,
    file_issue,
    read_parameters,
)

PARAMETERS = load_parameter_names(__file__)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="IssueBuilder",
        description="Issue builder. A chat that defines a request and files it.",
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


__all__ = ["file_issue", "get_be_spec", "get_fe_spec"]
