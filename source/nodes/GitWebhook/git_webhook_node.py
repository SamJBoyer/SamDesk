"""SamDesk.nodes entry point for Git Webhook (FE-only JSON source)."""

from __future__ import annotations

from typing import Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names

from git_webhook_app import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    build_ui,
    read_deliveries,
)

PARAMETERS = load_parameter_names(__file__)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    _ = parameters
    return FeSpec(
        name="git_webhook",
        description="Shows a signed pull request delivery and publishes the packet on a JSON source.",
        icon=None,
        default_width=DEFAULT_WIDTH,
        default_height=DEFAULT_HEIGHT,
        build=build_ui,
        parameters=PARAMETERS,
        native_graph=True,
    )


def get_be_spec() -> BeSpec | None:
    return None


__all__ = ["get_be_spec", "get_fe_spec", "read_deliveries"]
