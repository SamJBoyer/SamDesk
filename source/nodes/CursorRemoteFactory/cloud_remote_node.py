"""SamDesk.nodes entry point for the Cursor Remote Factory (FE + BE).

Model: ``cloud_remote_model`` (the board, the machine list, and the target
machine; no Dear PyGui). A graph runner imports this module to call
``get_model_spec``, so the view (``cloud_remote_frontend.app``) loads only when
``get_fe_spec`` is called, which only the canvas does.
BE: CloudRemoteManager, which launches Cursor cloud agents onto that machine.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any, Mapping, Optional

from samdesk_contracts import (
    BeSpec,
    FeSpec,
    load_parameter_names,
    load_secret_names,
    normalize_parameters,
)
from samdesk_contracts.runner.model import ModelSpec

from cloud_remote_actions import ACTIONS, PINS, SUMMARY
from cloud_remote_model import CursorRemoteFactoryModel

_ROOT = Path(__file__).resolve().parent
NODE_NAME = "CursorRemoteFactory"
PARAMETERS = load_parameter_names(__file__)
SECRETS = load_secret_names(__file__)
_VIEW = "cloud_remote_frontend.app"
_VIEW_NAMES = frozenset({"DEFAULT_HEIGHT", "DEFAULT_WIDTH", "build_ui", "read_parameters"})


def get_model_spec() -> ModelSpec:
    return ModelSpec(name=NODE_NAME, model=CursorRemoteFactoryModel)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    view = importlib.import_module(_VIEW)  # only the canvas calls this
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        view.build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name=NODE_NAME,
        description="Cursor Remote Factory — pick a remote, then queued, running, and completed orders.",
        icon=None,
        default_width=view.DEFAULT_WIDTH,
        default_height=view.DEFAULT_HEIGHT,
        build=build,
        backends=CursorRemoteFactoryModel.backends,
        parameters=PARAMETERS,
        backend_parameters={
            key: values[key]
            for key in CursorRemoteFactoryModel.backend_parameter_names
            if key in values
        },
        read_parameters=view.read_parameters,
        native_graph=True,
        actions=ACTIONS,
        summary=SUMMARY,
        pins=PINS,
    )


def get_be_spec() -> BeSpec | None:
    return BeSpec(
        name=NODE_NAME,
        argv=[sys.executable, "-u", "-m", "CloudRemoteManager"],
        cwd=str(_ROOT),
        secrets=SECRETS,
    )


def preview_fixtures(state: str) -> Optional[dict]:
    """The view's preview states (``tests/node_harness.py`` finds them here)."""
    return importlib.import_module(_VIEW).preview_fixtures(state)


def __getattr__(name: str) -> Any:
    """Older callers import view names from here; load the view for them on first use."""
    if name in _VIEW_NAMES:
        return getattr(importlib.import_module(_VIEW), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
