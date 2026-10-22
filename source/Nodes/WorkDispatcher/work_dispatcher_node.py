"""SamDesk.nodes entry point for WorkDispatcher (FE-only)."""

from __future__ import annotations

from pathlib import Path
from typing import Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters

from work_dispatcher_app import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    build_ui,
    change_target_label,
    list_tickets,
    poll_remote,
    read_parameters,
    send_ticket,
)

_ICON = str(
    Path(__file__).resolve().parent / "Etc" / "Artwork" / "ticket.png"
)

# Names this node recognizes, declared in parameters.yaml.
PARAMETERS = load_parameter_names(__file__)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    """FE spec, seeded with the repo and target label a graph saved for this member."""
    icon = _ICON if Path(_ICON).is_file() else None
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="work_dispatcher",
        description="Dispatch labeled GitHub issues. A POLL or WILDCARD cable refreshes the remote.",
        icon=icon,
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
    "change_target_label",
    "get_be_spec",
    "get_fe_spec",
    "list_tickets",
    "poll_remote",
    "send_ticket",
]
