"""SamDesk.nodes entry point for Scheduler (FE + BE).

FE: mode, held jobs, release / remove.
BE: SchedulerManager, which holds WORK and releases it onto cabled factories.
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

from scheduler_app import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    build_ui,
    list_jobs,
    read_parameters,
    release_job,
    remove_job,
    set_mode,
)

_ROOT = Path(__file__).resolve().parent
NODE_NAME = "scheduler"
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
        description="Hold work and release it serially, or pass it through in parallel.",
        icon=None,
        default_width=DEFAULT_WIDTH,
        default_height=DEFAULT_HEIGHT,
        build=build,
        backends=(NODE_NAME,),
        parameters=PARAMETERS,
        backend_parameters=values,
        read_parameters=read_parameters,
        native_graph=True,
    )


def get_be_spec() -> BeSpec | None:
    return BeSpec(
        name=NODE_NAME,
        argv=[sys.executable, "-u", "-m", "SchedulerManager"],
        cwd=str(_ROOT),
        secrets=SECRETS,
    )


__all__ = [
    "get_be_spec",
    "get_fe_spec",
    "list_jobs",
    "release_job",
    "remove_job",
    "set_mode",
]
