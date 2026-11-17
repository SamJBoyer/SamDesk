"""SamDesk.nodes entry point for Test Dispatcher (FE-only)."""

from __future__ import annotations

from typing import Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters

from test_dispatcher_actions import ACTIONS, PINS, SUMMARY

from test_dispatcher_app import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    build_ui,
    list_tickets,
    poll_remote,
    read_parameters,
    select_skill,
    send_ticket,
)

# Names this node recognizes, declared in parameters.yaml.
PARAMETERS = load_parameter_names(__file__)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    """FE spec, seeded with the skill and depth a graph saved for this member."""
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="TestDispatcher",
        description="Open pull requests. The selected skill is the request. A WHEN cable refreshes the remote.",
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
    "list_tickets",
    "poll_remote",
    "select_skill",
    "send_ticket",
]
