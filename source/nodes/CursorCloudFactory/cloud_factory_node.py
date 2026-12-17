"""SamDesk.nodes entry point for the Cursor Cloud Factory (FE + BE).

Model: ``cloud_factory_model`` (the board: queued, running, completed; no Dear
PyGui). A graph runner imports this module to call ``get_model_spec``, so the
view (``cloud_factory_frontend.app``, requires ``[canvas]``) loads only when
``get_fe_spec`` is called, which only the canvas does.
BE: CloudFactoryManager, which launches Cursor cloud agents, follows them to a
pull request, and links the pull to its issue.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Mapping, Optional

from samdesk_contracts import (
    BeSpec,
    FeSpec,
    load_parameter_names,
    load_secret_names,
    normalize_parameters,
)

from samdesk_contracts.runner.model import ModelSpec

from cloud_factory_actions import ACTIONS, PINS, SUMMARY
from cloud_factory_model import CursorCloudFactoryModel

_CLOUD_FACTORY_ROOT = Path(__file__).resolve().parent
NODE_NAME = "CursorCloudFactory"
_ICON = str(_CLOUD_FACTORY_ROOT / "Etc" / "Artwork" / "icon.png")

# Names this node recognizes, declared in parameters.yaml.
PARAMETERS = load_parameter_names(__file__)
SECRETS = load_secret_names(__file__)
_VIEW = "cloud_factory_frontend.app"


def get_model_spec() -> ModelSpec:
    return ModelSpec(name=NODE_NAME, model=CursorCloudFactoryModel)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    view = importlib.import_module(_VIEW)  # only the canvas calls this

    icon = _ICON if Path(_ICON).is_file() else None
    values = normalize_parameters(parameters, PARAMETERS)

    return FeSpec(
        name=NODE_NAME,
        description="Cursor Cloud Factory — queued, running, and completed orders.",
        icon=icon,
        default_width=view.DEFAULT_WIDTH,
        default_height=view.DEFAULT_HEIGHT,
        build=view.bind_build(values),
        backends=CursorCloudFactoryModel.backends,
        parameters=PARAMETERS,
        read_parameters=view.read_parameters,
        native_graph=True,
        actions=ACTIONS,
        summary=SUMMARY,
        pins=PINS,
    )


def get_be_spec() -> BeSpec | None:
    return BeSpec(
        name=NODE_NAME,
        argv=[sys.executable, "-u", "-m", "CloudFactoryManager"],
        cwd=str(_CLOUD_FACTORY_ROOT),
        secrets=SECRETS,
    )

