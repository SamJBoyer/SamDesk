"""SamDesk.nodes entry point for GH Access Node (FE-only GH output).

A graph runner imports this module to call ``get_model_spec``, so it imports
no Dear PyGui: the view (``gh_access_app``) loads only when ``get_fe_spec`` is
called, which only the canvas does.
"""

from __future__ import annotations

import importlib
from typing import Any, Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters
from samdesk_contracts.runner.model import ModelSpec

from gh_access_actions import ACTIONS, PINS, SUMMARY
from gh_access_model import GhAccessModel

PARAMETERS = load_parameter_names(__file__)
_VIEW = "gh_access_app"
_VIEW_NAMES = frozenset(
    {"DEFAULT_HEIGHT", "DEFAULT_WIDTH", "build_ui", "get_remote_status", "read_parameters", "set_gh_url"}
)


def get_model_spec() -> ModelSpec:
    return ModelSpec(name="GhAccessNode", model=GhAccessModel)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    view = importlib.import_module(_VIEW)
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        view.build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="GhAccessNode",
        description="GH Access Node. Broadcasts a repo URL on a repo pin and the selected branch on a target pin.",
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


def preview_fixtures(state: str) -> Optional[dict]:
    """The view's preview states (``tools/scripts/node_preview.py`` finds them here)."""
    return importlib.import_module(_VIEW).preview_fixtures(state)


def __getattr__(name: str) -> Any:
    """Older callers import view names from here; load the view for them on first use."""
    if name in _VIEW_NAMES:
        return getattr(importlib.import_module(_VIEW), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["get_be_spec", "get_fe_spec", "get_model_spec"]
