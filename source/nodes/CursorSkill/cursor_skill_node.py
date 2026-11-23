"""SamDesk.nodes entry point for Cursor Skill (FE-only COMMAND output)."""

from __future__ import annotations

from typing import Mapping, Optional

from samdesk_contracts import BeSpec, FeSpec, load_parameter_names, normalize_parameters

from cursor_skill_actions import ACTIONS, PINS, SUMMARY
from cursor_skill_app import (
    DEFAULT_HEIGHT,
    DEFAULT_WIDTH,
    build_ui,
    list_skills,
    read_parameters,
    select_skill,
)

PARAMETERS = load_parameter_names(__file__)


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec | None:
    values = normalize_parameters(parameters, PARAMETERS)

    def build(parent: str, **kwargs: object) -> None:
        build_ui(parent, parameters=values, **kwargs)  # type: ignore[arg-type]

    return FeSpec(
        name="CursorSkill",
        description="Cursor Skill. Pick a skill on the cabled repo at the target branch. Its SKILL.md leaves on the command pin.",
        icon=None,
        default_width=DEFAULT_WIDTH,
        default_height=DEFAULT_HEIGHT,
        build=build,
        parameters=PARAMETERS,
        read_parameters=read_parameters,
        native_graph=True,
        actions=ACTIONS,
        summary=SUMMARY,
        pins=PINS,
    )


def get_be_spec() -> BeSpec | None:
    return None


__all__ = [
    "get_be_spec",
    "get_fe_spec",
    "list_skills",
    "select_skill",
]
