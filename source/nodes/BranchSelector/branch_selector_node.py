"""SamDesk.nodes entry point for Branch Selector (FE-only).

A graph runner imports this module to call ``get_model_spec``, so it imports
no Dear PyGui: the view (``branch_selector_app``) loads only when
``get_fe_spec`` is called, which only the canvas does.
"""

from __future__ import annotations

import importlib
from typing import Any, Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters
from samdesk_contracts.runner.model import ModelSpec

from branch_selector_actions import ACTIONS, PINS, SUMMARY
from branch_selector_model import BranchSelectorModel

# Names this node recognizes, declared in parameters.yaml.
PARAMETERS = load_parameter_names(__file__)
_VIEW = "branch_selector_app"
_VIEW_NAMES = frozenset(
    {
        "DEFAULT_HEIGHT",
        "DEFAULT_WIDTH",
        "build_ui",
        "highlight_ticket",
        "list_tickets",
        "poll_remote",
        "read_parameters",
        "send_tickets",
        "set_green_box",
        "set_pr_box",
        "set_red_box",
    }
)


def get_model_spec() -> ModelSpec:
    return ModelSpec(name="BranchSelector", model=BranchSelectorModel)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    """FE spec, seeded with the filters and depth a graph saved for this member."""
    view = importlib.import_module(_VIEW)
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        view.build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="BranchSelector",
        description="Branches on the cabled repo. A row broadcasts the branch, then fires WHEN.",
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


__all__ = [
    "get_be_spec",
    "get_fe_spec",
    "get_model_spec",
    "highlight_ticket",
    "list_tickets",
    "poll_remote",
    "send_tickets",
    "set_green_box",
    "set_pr_box",
    "set_red_box",
]
