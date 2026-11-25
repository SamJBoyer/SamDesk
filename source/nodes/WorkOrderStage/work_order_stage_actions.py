"""WorkOrderStage: its pins and one-line summary, declared as data.

There is no public call. The cables are the interface. ``API.md`` says so,
and ``tests/test_action_parity.py`` holds the two together. See
``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import NodeAction, PinSpec

SUMMARY = "Merges a repo, a target, and a command when WHEN fires, and posts that work order."

PINS: tuple[PinSpec, ...] = (
    PinSpec(
        "when",
        "when",
        "in",
        required=True,
        description="Act now. Merge the inputs and post when that merge is new.",
    ),
    PinSpec(
        "repo",
        "repo",
        "in",
        required=True,
        description='Repository. The dict carries "repo_url".',
    ),
    PinSpec(
        "target",
        "target",
        "in",
        required=True,
        description='Branch "ref", or issue number "issue".',
    ),
    PinSpec(
        "command",
        "command",
        "in",
        required=True,
        description='Prompt. The dict carries "instructions".',
    ),
    PinSpec(
        "work_order",
        "work_order",
        "out",
        required=True,
        description="The posted work order, the same flat dict Redis holds.",
    ),
)

ACTIONS: tuple[NodeAction, ...] = ()
