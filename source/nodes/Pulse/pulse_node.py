"""SamDesk.nodes entry point for Pulse (FE-only WHEN timer).

A graph runner imports this module to call ``get_model_spec``, so it imports
no Dear PyGui: the view (``pulse_app``) loads only when ``get_fe_spec`` is
called, which only the canvas does.
"""

from __future__ import annotations

import importlib
from typing import Any, Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters
from samdesk_contracts.runner.model import ModelSpec

from pulse_actions import ACTIONS, PINS, SUMMARY
from pulse_model import PulseModel

PARAMETERS = load_parameter_names(__file__)
_VIEW = "pulse_app"
_VIEW_NAMES = frozenset({"DEFAULT_HEIGHT", "DEFAULT_WIDTH", "build_ui", "pulse", "read_parameters"})


def get_model_spec() -> ModelSpec:
    return ModelSpec(name="Pulse", model=PulseModel)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    view = importlib.import_module(_VIEW)
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        view.build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="Pulse",
        description="Pulse. Timer and tap that fire WHEN.",
        icon=None,
        default_width=view.DEFAULT_WIDTH,
        default_height=view.DEFAULT_HEIGHT,
        build=build,
        parameters=PARAMETERS,
        read_parameters=view.read_parameters,
        native_graph=True,
        actions=ACTIONS,
        summary=SUMMARY,
        pins=PINS,
    )


def get_be_spec() -> BeSpec | None:
    return None


def __getattr__(name: str) -> Any:
    """Older callers import view names from here; load the view for them on first use."""
    if name in _VIEW_NAMES:
        return getattr(importlib.import_module(_VIEW), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["get_be_spec", "get_fe_spec", "get_model_spec", "pulse"]
