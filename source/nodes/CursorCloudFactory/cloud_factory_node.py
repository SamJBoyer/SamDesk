"""SamDesk.nodes entry point for the Cursor Cloud Factory (FE + BE).

FE: queued orders and running agents (requires ``[canvas]``).
BE: CloudFactoryManager, which launches Cursor cloud agents and follows them.
"""

from __future__ import annotations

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

from cloud_factory_actions import ACTIONS, PINS, SUMMARY

_CLOUD_FACTORY_ROOT = Path(__file__).resolve().parent
NODE_NAME = "CursorCloudFactory"
_ICON = str(_CLOUD_FACTORY_ROOT / "Etc" / "Artwork" / "icon.png")

# Names this node recognizes, declared in parameters.yaml.
PARAMETERS = load_parameter_names(__file__)
SECRETS = load_secret_names(__file__)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    from cloud_factory_frontend.app import (
        DEFAULT_HEIGHT,
        DEFAULT_WIDTH,
        bind_build,
        read_parameters,
    )

    icon = _ICON if Path(_ICON).is_file() else None
    values = normalize_parameters(parameters, PARAMETERS)

    return FeSpec(
        name=NODE_NAME,
        description="Cursor Cloud Factory — queued, running, and completed orders.",
        icon=icon,
        default_width=DEFAULT_WIDTH,
        default_height=DEFAULT_HEIGHT,
        build=bind_build(values),
        backends=(NODE_NAME,),
        parameters=PARAMETERS,
        read_parameters=read_parameters,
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

