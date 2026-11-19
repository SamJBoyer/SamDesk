"""SamDesk.nodes entry point for Issue Selector (FE-only)."""

from __future__ import annotations

from typing import Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters

from issue_selector_actions import ACTIONS, PINS, SUMMARY

from issue_selector_app import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    build_ui,
    change_target_label,
    list_tickets,
    poll_remote,
    read_parameters,
    send_tickets,
)

# Names this node recognizes, declared in parameters.yaml.
PARAMETERS = load_parameter_names(__file__)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    """FE spec, seeded with the repo and target label a graph saved for this member."""
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="IssueSelector",
        description=(
            "Dispatch labeled GitHub issues. The output ring picks a work order, "
            "the issue text, or the issue reference. A WHEN cable in refreshes the "
            "remote. A ticket that sends fires WHEN out once, after that output."
        ),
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
    "change_target_label",
    "get_be_spec",
    "get_fe_spec",
    "list_tickets",
    "poll_remote",
    "send_tickets",
]
