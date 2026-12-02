"""SamDesk.nodes entry point for Work Stage (FE-only).

A graph runner imports this module to call ``get_model_spec``, so it imports
no Dear PyGui: the view (``work_order_stage_app``) loads only when
``get_fe_spec`` is called, which only the canvas does.
"""

from __future__ import annotations

import importlib
from typing import Any, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters
from samdesk_contracts.runner.model import ModelSpec

from work_order_stage_actions import ACTIONS, PINS, SUMMARY
from work_order_stage_model import WorkOrderStageModel

PARAMETERS = load_parameter_names(__file__)
_VIEW = "work_order_stage_app"
_VIEW_NAMES = frozenset({"DEFAULT_HEIGHT", "DEFAULT_WIDTH", "build_ui"})


def get_model_spec() -> ModelSpec:
    return ModelSpec(name="WorkOrderStage", model=WorkOrderStageModel)


def get_fe_spec(parameters=None) -> FeSpec | None:
    normalize_parameters(parameters, PARAMETERS)
    view = importlib.import_module(_VIEW)

    return FeSpec(
        name="WorkOrderStage",
        description="Work stage. Joins a repo, a target, and a command into one work order.",
        icon=None,
        default_width=view.DEFAULT_WIDTH,
        default_height=view.DEFAULT_HEIGHT,
        build=view.build_ui,
        parameters=PARAMETERS,
        native_graph=True,
        actions=ACTIONS,
        summary=SUMMARY,
        pins=PINS,
    )


def get_be_spec() -> BeSpec | None:
    return None


def preview_fixtures(state: str) -> Optional[dict]:
    """The view's preview states (``tools/scripts/node_preview.py`` finds them here)."""
    return importlib.import_module(_VIEW).preview_fixtures(state)


def __getattr__(name: str) -> Any:
    """Older callers import view names from here; load the view for them on first use."""
    if name in _VIEW_NAMES:
        return getattr(importlib.import_module(_VIEW), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["get_be_spec", "get_fe_spec", "get_model_spec"]
