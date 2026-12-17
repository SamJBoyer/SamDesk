"""SamDesk.nodes entry point for VisionBoard (FE-only).

VisionBoard has no node model, by decision (see ``README.md`` and
``source/contracts/redis/runner.md``, "VisionBoard"): it has no pins, no
actions and no logic, and its notes and containers are graph parameters
(``NOTES``, ``CONTAINERS``) that a design command sets. A runner reports it
``no_model`` and keeps those strings as given.

A runner still imports this module to look for ``get_model_spec``, so it
imports no Dear PyGui: the view (``vision_board_frontend.app``) loads only
when ``get_fe_spec`` is called, which only the canvas does.
"""

from __future__ import annotations

import importlib
from typing import Any, Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters

from vision_board_actions import ACTIONS, PINS, SUMMARY

PARAMETERS = load_parameter_names(__file__)

NODE_NAME = "VisionBoard"
_VIEW = "vision_board_frontend.app"
_VIEW_NAMES = frozenset({"DEFAULT_HEIGHT", "DEFAULT_WIDTH", "build_ui", "read_parameters"})


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    """FE spec, seeded with the board layout a graph saved for this member."""
    view = importlib.import_module(_VIEW)
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        view.build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name=NODE_NAME,
        description="Sticky-note board with containers, pan and zoom.",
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


__all__ = ["get_be_spec", "get_fe_spec"]
