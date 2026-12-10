"""WorkOrderStage: its pins and one-line summary, declared as data.

There is no public call. The cables are the interface. ``API.md`` says so,
and ``tests/test_action_parity.py`` holds the two together. See
``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import NodeAction, PinSpec

SUMMARY = "Joins a repo, a target, and a command into one work order, sent when a WHEN arrives."

PINS: tuple[PinSpec, ...] = (
    PinSpec(
        "when",
        "when",
        "in",
        required=True,
        description="A pulse sends the work order. Nothing else does: a changed input waits for it.",
    ),
    PinSpec(
        "repo",
        "repo",
        "in",
        required=True,
        description="Repository URL. A branch target does not name the repo.",
    ),
    PinSpec(
        "target",
        "target",
        "in",
        required=True,
        description="Branch name, or an issue reference: #123 or the issue URL.",
    ),
    PinSpec(
        "command",
        "command",
        "in",
        required=True,
        description="The prompt. Outputs commit this text; a keystroke does not send.",
    ),
    PinSpec(
        "work_order",
        "work_order",
        "out",
        required=True,
        description="The task stage that receives the work order.",
    ),
)

ACTIONS: tuple[NodeAction, ...] = ()
