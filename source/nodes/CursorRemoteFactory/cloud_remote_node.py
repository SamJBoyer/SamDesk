"""SamDesk.nodes entry point for the Cursor Remote Factory (FE + BE).

FE: remote dropdown, queued orders, running agents, completed orders.
BE: CloudRemoteManager, which launches Cursor cloud agents onto that machine.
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

from cloud_remote_actions import ACTIONS, PINS, SUMMARY

from cloud_remote_frontend.app import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    build_ui,
    read_parameters,
)

_ROOT = Path(__file__).resolve().parent
NODE_NAME = "CursorRemoteFactory"
PARAMETERS = load_parameter_names(__file__)
SECRETS = load_secret_names(__file__)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name=NODE_NAME,
        description="Cursor Remote Factory — pick a remote, then queued, running, and completed orders.",
        icon=None,
        default_width=DEFAULT_WIDTH,
        default_height=DEFAULT_HEIGHT,
        build=build,
        backends=(NODE_NAME,),
        parameters=PARAMETERS,
        backend_parameters={
            key: values[key] for key in ("MACHINE",) if key in values
        },
        read_parameters=read_parameters,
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
