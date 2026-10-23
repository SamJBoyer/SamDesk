"""SamDesk.nodes entry point for Work Stage (FE-only)."""

from __future__ import annotations

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names

from work_stage_app import DEFAULT_HEIGHT, DEFAULT_WIDTH, build_ui, stamp

PARAMETERS = load_parameter_names(__file__)


def get_fe_spec(parameters=None) -> FeSpec | None:
    _ = parameters

    return FeSpec(
        name="work_stage",
        description="Work stage. Joins who, what, when, and why, and hands where to a factory.",
        icon=None,
        default_width=DEFAULT_WIDTH,
        default_height=DEFAULT_HEIGHT,
        build=build_ui,
        parameters=PARAMETERS,
        native_graph=True,
    )


def get_be_spec() -> BeSpec | None:
    return None


__all__ = ["get_be_spec", "get_fe_spec", "stamp"]
