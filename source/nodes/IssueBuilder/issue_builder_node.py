"""SamDesk.nodes entry point for Git Issue Builder (FE-only REPO input).

A graph runner imports this module to call ``get_model_spec``, so it imports
no Dear PyGui: the view (``issue_builder_app``) loads only when ``get_fe_spec``
is called, which only the canvas does.
"""

from __future__ import annotations

import importlib
from typing import Any, Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters
from samdesk_contracts.runner.model import ModelSpec

from issue_builder_actions import ACTIONS, PINS, SUMMARY
from issue_builder_model import IssueBuilderModel

PARAMETERS = load_parameter_names(__file__)
_VIEW = "issue_builder_app"
_VIEW_NAMES = frozenset(
    {"DEFAULT_HEIGHT", "DEFAULT_WIDTH", "build_ui", "file_issue", "read_parameters"}
)


def get_model_spec() -> ModelSpec:
    return ModelSpec(name="IssueBuilder", model=IssueBuilderModel)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    view = importlib.import_module(_VIEW)
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        view.build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="IssueBuilder",
        description="Issue builder. A chat that defines a request and files it.",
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


__all__ = ["file_issue", "get_be_spec", "get_fe_spec", "get_model_spec"]
