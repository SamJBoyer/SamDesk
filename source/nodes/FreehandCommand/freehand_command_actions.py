"""FreehandCommand: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec

SUMMARY = "Broadcasts a prompt the operator commits, on a COMMAND pin."

PINS: tuple[PinSpec, ...] = (
    PinSpec(
        "command",
        "command",
        "out",
        required=False,
        description="The committed prompt.",
    ),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="INSERT_PROMPT",
        fn="freehand_command_app.insert_prompt",
        summary="Replace the text with a prompt and broadcast it on the COMMAND pin.",
        params=(
            ActionParam("prompt", "str", "The prompt to show and broadcast."),
        ),
        returns="bool: false when that tag is not hosted.",
    ),
)
