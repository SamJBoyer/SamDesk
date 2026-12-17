"""CursorSkill: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec

SUMMARY = "Lists Cursor skills on the cabled repo at the target branch and broadcasts the chosen SKILL.md as a command."

PINS: tuple[PinSpec, ...] = (
    PinSpec(
        "target",
        "target",
        "in",
        required=False,
        description="Branch whose .cursor/skills is listed. Unconnected uses the default branch.",
    ),
    PinSpec(
        "repo",
        "repo",
        "in",
        required=True,
        description="Repository URL.",
    ),
    PinSpec(
        "command",
        "command",
        "out",
        required=False,
        description="The selected skill: one path line, then SKILL.md.",
    ),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="LIST_SKILLS",
        fn="cursor_skill_app.list_skills",
        summary="Skill directories under .cursor/skills at the current repo and target branch.",
        returns="[name, ...]",
        read_only=True,
    ),
    NodeAction(
        name="SELECT_SKILL",
        fn="cursor_skill_app.select_skill",
        summary="Select one name from LIST_SKILLS and broadcast its SKILL.md as the command.",
        params=(
            ActionParam(
                "skill",
                "str",
                "A name from LIST_SKILLS, the directory under .cursor/skills.",
            ),
        ),
        returns="bool: false when the name is absent or the tag is not hosted.",
    ),
)
