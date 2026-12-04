"""SamDesk.nodes entry point for StickyNote (FE-only, no model)."""

from __future__ import annotations

import importlib
from typing import Any, Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters

from sticky_note_actions import ACTIONS, PINS, SUMMARY

PARAMETERS = load_parameter_names(__file__)

NODE_NAME = "StickyNote"
_VIEW = "sticky_note_app"
_VIEW_NAMES = frozenset({"DEFAULT_HEIGHT", "DEFAULT_WIDTH", "build_ui", "read_parameters"})


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    view = importlib.import_module(_VIEW)
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        view.build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name=NODE_NAME,
        description="Yellow sticky square for notes on the graph.",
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
    return importlib.import_module(_VIEW).preview_fixtures(state)


def __getattr__(name: str) -> Any:
    if name in _VIEW_NAMES:
        return getattr(importlib.import_module(_VIEW), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["get_be_spec", "get_fe_spec"]