"""TaskStage: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import NodeAction, PinSpec

SUMMARY = "Joins a work order with the chosen model and hands the task to the factory; a cabled WHEN holds the order until the pulse."

PINS: tuple[PinSpec, ...] = (
    PinSpec(
        "when",
        "when",
        "in",
        required=False,
        description="When cabled, a pulse releases the held work order. Uncabled, orders pass through on arrival.",
    ),
    PinSpec("model", "model", "in", required=True, description="The model that will do the work."),
    PinSpec(
        "work_order",
        "work_order",
        "in",
        required=True,
        description="A work order from a dispatcher: repo, target, and command.",
    ),
    PinSpec("task", "task", "out", required=True, description="The factory (or switch) that receives the task."),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="STAMP",
        fn="task_stage_app.stamp",
        summary="A WHEN arrival. Release the held work order, or arm a short window and say the stage is empty.",
        returns="nothing",
        external=True,
    ),
)
