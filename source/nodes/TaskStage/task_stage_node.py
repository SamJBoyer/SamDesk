"""SamDesk.nodes entry point for Task Stage (FE-only)."""

from __future__ import annotations

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names

from task_stage_actions import ACTIONS, PINS, SUMMARY

from task_stage_app import DEFAULT_HEIGHT, DEFAULT_WIDTH, build_ui, stamp

PARAMETERS = load_parameter_names(__file__)


def get_fe_spec(parameters=None) -> FeSpec | None:
    _ = parameters

    return FeSpec(
        name="TaskStage",
        description="Task stage. Joins a work order with the model and hands the task to a factory. A cabled WHEN holds the order until the pulse.",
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


__all__ = ["get_be_spec", "get_fe_spec", "stamp"]
