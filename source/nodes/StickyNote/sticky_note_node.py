"""SamDesk.nodes entry point for Sticky Note (FE-only).

A graph runner imports this module to call ``get_model_spec``, so it imports
no Dear PyGui: the view (``sticky_note_app``) loads only when ``get_fe_spec``
is called, which only the canvas does.
"""

from __future__ import annotations

import importlib
from typing import Any, Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters
from samdesk_contracts.runner.model import ModelSpec

from sticky_note_actions import ACTIONS, PINS, SUMMARY
from sticky_note_model import StickyNoteModel

PARAMETERS = load_parameter_names(__file__)
_VIEW = "sticky_note_app"


def get_model_spec() -> ModelSpec:
    return ModelSpec(name="StickyNote", model=StickyNoteModel)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    view = importlib.import_module(_VIEW)
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        view.build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="StickyNote",
        description="Sticky note. A yellow square for a note on the graph.",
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
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply."""
    return importlib.import_module(_VIEW).preview_fixtures(state)
