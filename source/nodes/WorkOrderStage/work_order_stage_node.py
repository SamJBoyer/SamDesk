"""SamDesk.nodes entry point for Work Stage (FE-only)."""

from __future__ import annotations

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters

from work_order_stage_actions import ACTIONS, PINS, SUMMARY

from work_order_stage_app import DEFAULT_HEIGHT, DEFAULT_WIDTH, build_ui

PARAMETERS = load_parameter_names(__file__)


def get_fe_spec(parameters=None) -> FeSpec | None:
    normalize_parameters(parameters, PARAMETERS)

    return FeSpec(
        name="WorkOrderStage",
        description="Work stage. Joins a repo, a target, and a command into one work order.",
        icon=None,
        default_width=DEFAULT_WIDTH,
        default_height=DEFAULT_HEIGHT,
        build=build_ui,
        parameters=PARAMETERS,
        native_graph=True,
        actions=ACTIONS,
        summary=SUMMARY,
        pins=PINS,
    )


def get_be_spec() -> BeSpec | None:
    return None


__all__ = ["get_be_spec", "get_fe_spec"]
